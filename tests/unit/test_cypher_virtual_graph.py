# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e7b14-6c3f-4a82-9b71-2f8e4d6a0c35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2168 (amended 2026-12-25): virtual nodes and relationships, as APOC makes them.

Each statement is parsed, translated and run on an in-memory DuckDB, its rows assembled and
numbered as the surfaces number them, over pets, their breeds, the assignments of employees to
them, and the employees: rex (1) and fido (2) in the care of ada (10), rex of bo (11) too, and tom
(3) in nobody's.
"""

# Requirements: REQ-2168, REQ-2448, REQ-2176

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import sqlglot.expressions as exp

from provisa.bolt import packstream
from provisa.cypher.command_call import parse_command_call
from provisa.cypher.parser import (
    CypherParseError,
    has_write_clause,
    parse_cypher,
    parse_cypher_statement,
    writes_in,
)
from provisa.ephemeral import seam
from provisa.gql import assembler
from provisa.gql.assembler import assemble_rows, take_overrun, to_serializable
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import NODE_NUMBER, CypherTranslateError, GraphVarKind
from provisa.graph_analytics import node_numbers
from provisa.transpiler.transpile import transpile_to_duckdb

pytestmark = pytest.mark.unit


def _node(label: str, table: str, table_id: int, columns: list[str]) -> NodeMapping:
    every = {c: c for c in ["id", *columns]}
    return NodeMapping(
        label=label,
        type_name=label,
        domain_label=None,
        table_label=label,
        table_id=table_id,
        source_id="pg-main",
        id_column="id",
        pk_columns=["id"],
        catalog_name="pg",
        schema_name="public",
        table_name=table,
        properties=every,
        physical_properties=every,
    )


def _rel(name: str, source: str, column: str, target: str, to: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=name,
        source_label=source,
        target_label=target,
        join_source_column=column,
        join_target_column=to,
        field_name=name.lower(),
    )


GRAPH = CypherLabelMap(
    nodes={
        "Pet": _node("Pet", "pets", 1, ["name", "breed_id"]),
        "Breed": _node("Breed", "breeds", 2, ["name"]),
        "Assignment": _node("Assignment", "assignments", 3, ["pet_id", "employee_id", "duty"]),
        "Employee": _node("Employee", "employees", 4, ["name"]),
    },
    relationships={
        "OF_BREED": _rel("OF_BREED", "Pet", "breed_id", "Breed", "id"),
        "HAS": _rel("HAS", "Pet", "id", "Assignment", "pet_id"),
        "TO": _rel("TO", "Assignment", "employee_id", "Employee", "id"),
    },
)

CARED = "MATCH (p:Pet)-[:HAS]->(a:Assignment)-[:TO]->(e:Employee) "
CALL = "apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e)"


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    con.execute("CREATE TABLE pg.public.breeds AS SELECT 7 AS id, 'collie' AS name")
    con.execute("CREATE TABLE pg.public.pets (id INTEGER, name VARCHAR, breed_id INTEGER)")
    con.execute("INSERT INTO pg.public.pets VALUES (1,'rex',7), (2,'fido',7), (3,'tom',NULL)")
    con.execute(
        "CREATE TABLE pg.public.assignments (id INTEGER, pet_id INTEGER, employee_id INTEGER, "
        "duty VARCHAR)"
    )
    con.execute(
        "INSERT INTO pg.public.assignments VALUES (100,1,10,'walk'), (101,2,10,'feed'), "
        "(102,1,11,'groom')"
    )
    con.execute("CREATE TABLE pg.public.employees (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO pg.public.employees VALUES (10,'ada'), (11,'bo')")
    return con


@pytest.fixture
def run(con, monkeypatch):
    """The rows a statement answers. ``run.registered``: every identity the control plane was asked
    to number."""
    registered: dict[str, int] = {}

    async def register(_db, _table, _kind, found):
        for identity in found:
            registered.setdefault(identity, len(registered) + 1)
        return {i: registered[i] for i in found}

    monkeypatch.setattr(assembler, "_register_ids", register)

    def rows(query: str, params: dict[str, Any] | None = None) -> list[list[Any]]:
        given = params or {}
        tree, ordered, graph_vars = cypher_to_sql(parse_cypher(query, GRAPH), GRAPH, given)
        tree = apply_graph_rewrites(tree, graph_vars, GRAPH)
        ids: set[str] = set()
        for item in tree.expressions:
            if any(
                n.name == NODE_NUMBER for n in item.find_all(exp.Anonymous)
            ):  # returned as it is
                ids.add(item.alias_or_name)
        tree = node_numbers._mark(tree) if ids else tree  # pyright: ignore[reportPrivateUsage]
        sql = transpile_to_duckdb(tree.sql(dialect="postgres"), generated=False)
        cur = con.execute(sql, [given[n] for n in ordered])
        names = [d[0] for d in cur.description]
        raw = take_overrun([dict(zip(names, r)) for r in cur.fetchall()])
        answered = [to_serializable(r, keep_values=True) for r in assemble_rows(raw, graph_vars)]

        async def numbered():
            state = SimpleNamespace(model_db=object())
            held = await seam.identified(answered, state, None, None)
            return await node_numbers.numbered(held, frozenset(ids), state)

        found = asyncio.run(numbered())
        return [[r[c] for c in names] for r in found]

    rows.registered = registered
    return rows


def _ends(edge: dict[str, Any]) -> tuple[str, str]:
    return edge["startNode"]["properties"]["name"], edge["endNode"]["properties"]["name"]


class TestTheCollapsedPath:
    def test_a_path_collapsed_to_one_edge(self, run):
        rows = run(CARED + f"RETURN p, e, {CALL} AS r ORDER BY a.id")
        assert [_ends(r) for _, _, r in rows] == [("rex", "ada"), ("fido", "ada"), ("rex", "bo")]
        for p, e, r in rows:
            assert (r["type"], r["properties"], r["virtual"]) == ("CARED_FOR_BY", {}, True)
            # Its ends are the nodes beside it, by the numbers those have.
            assert (r["start"], r["end"]) == (p["id"], e["id"])
            assert (r["startNode"], r["endNode"]) == (p, e)

    def test_ends_and_middles_of_no_label(self, run):
        # The requirement's own statement.
        rows = run(f"MATCH (p)-[:HAS]->()-[:TO]->(e) RETURN p, e, {CALL}")
        assert sorted(_ends(r) for _, _, r in rows) == [
            ("fido", "ada"),
            ("rex", "ada"),
            ("rex", "bo"),
        ]
        assert all((r["startNode"], r["endNode"]) == (p, e) for p, e, r in rows)

    def test_each_has_a_number_of_its_own(self, run):
        found = [r["identity"] for (r,) in run(CARED + f"RETURN {CALL} AS r")]
        assert len(set(found)) == 3
        # No registered one's (positive), no session's (counting down from -1), exact in 53 bits.
        assert all(-(2**53) <= n <= -(2**52) for n in found)

    def test_nothing_of_it_is_registered(self, run):
        run(CARED + f"RETURN {CALL} AS r")
        assert sorted(run.registered) == ["Employee|10", "Employee|11", "Pet|1", "Pet|2"]

    def test_unaliased_it_is_named_as_written(self, run):
        ((r,),) = run(CARED + f"WHERE a.id = 100 RETURN {CALL}")
        assert r["type"] == "CARED_FOR_BY"

    def test_carried_by_a_with(self, run):
        rows = run(
            CARED + "WITH p, e, a, apoc.create.vRelationship(p, 'CARED_FOR_BY', {duty: a.duty}, e) "
            "AS r RETURN r, type(r), r.duty, startNode(r) ORDER BY a.id"
        )
        assert [(r["properties"], t, d) for r, t, d, _ in rows] == [
            ({"duty": "walk"}, "CARED_FOR_BY", "walk"),
            ({"duty": "feed"}, "CARED_FOR_BY", "feed"),
            ({"duty": "groom"}, "CARED_FOR_BY", "groom"),
        ]
        assert [s["properties"]["name"] for *_, s in rows] == ["rex", "fido", "rex"]

    @pytest.mark.parametrize(
        "collected",
        [
            f"RETURN e.name AS name, collect({CALL}) AS rels ORDER BY name",
            f"WITH e, {CALL} AS r RETURN e.name AS name, collect(r) AS rels ORDER BY name",
            f"WITH e, collect({CALL}) AS rels RETURN e.name AS name, rels ORDER BY name",
        ],
    )
    def test_collected(self, run, collected):
        (_, adas), (_, bos) = run(CARED + collected)
        assert sorted(_ends(r) for r in adas) == [("fido", "ada"), ("rex", "ada")]
        assert [_ends(r) for r in bos] == [("rex", "bo")]
        assert all(r["virtual"] and isinstance(r["identity"], int) for r in [*adas, *bos])

    def test_a_node_an_earlier_with_carries_is_grouped_by(self, run):
        rows = run(
            CARED + f"WITH e, collect({CALL}) AS rels WITH e, sum(size(rels)) AS n "
            "RETURN e.name, n ORDER BY e.name"
        )
        assert rows == [["ada", 2], ["bo", 1]]

    def test_collected_and_unwound(self, run):
        made = "apoc.create.vRelationship(p, 'C', {of: a.id, duty: a.duty}, e)"
        rows = run(
            CARED + f"WITH collect({made}) AS rels UNWIND rels AS r "
            "RETURN r, type(r), r.of, keys(r) ORDER BY r.of"
        )
        assert [_ends(r) for r, *_ in rows] == [("rex", "ada"), ("fido", "ada"), ("rex", "bo")]
        assert [(t, of, sorted(k)) for _, t, of, k in rows] == [
            ("C", n, ["duty", "of"]) for n in (100, 101, 102)
        ]
        again = run(
            CARED + f"WITH collect({made}) AS rels UNWIND rels AS r WITH r WHERE r.of > 100 "
            "RETURN r.of, r.duty, count(*) ORDER BY r.duty"
        )
        assert again == [[101, "feed", 1], [102, "groom", 1]]
        ((n, distinct, rels),) = run(
            CARED + f"WITH collect({made}) AS rels UNWIND rels AS r "
            "RETURN count(r) AS n, count(DISTINCT r) AS d, collect(r) AS rels"
        )
        assert (n, distinct, len(rels)) == (3, 3, 3)

    def test_its_values_order_as_what_they_are(self, run):
        # Numbers by size, not by their text.
        made = "apoc.create.vNode([], {n: a.id - 95})"  # 5, 6, 7
        rows = run(
            CARED + "WITH apoc.create.vNode([], {n: (a.id - 99) * 5}) AS v RETURN v.n ORDER BY v.n"
        )
        assert rows == [[5], [10], [15]]
        rows = run(CARED + f"RETURN {made}.n ORDER BY {made}.n DESC")
        assert rows == [[7], [6], [5]]

    def test_its_properties_aggregate(self, run):
        rows = run(
            CARED + "WITH e, count(*) AS n, collect(a.duty) AS duties, p "
            "RETURN apoc.create.vRelationship(e, 'CARES_FOR', {n: n, duties: duties, of: {a: 1}}, "
            "p) AS r ORDER BY e.id, p.id"
        )
        assert rows[0][0]["properties"] == {"n": 1, "duties": ["walk"], "of": {"a": 1}}

    def test_its_properties_after_a_with(self, run):
        ((props, keys),) = run(
            CARED + "WHERE a.id = 100 WITH apoc.create.vRelationship(p, 'C', {duty: a.duty}, e) "
            "AS r RETURN properties(r) AS props, keys(r) AS keys"
        )
        assert (props, keys) == ({"duty": "walk"}, ["duty"])

    def test_the_same_one_is_one(self, run):
        rows = run(CARED + f"WHERE a.id = 100 RETURN {CALL} AS r, {CALL} AS s")
        assert rows[0][0] == rows[0][1]
        assert run(CARED + f"RETURN count(DISTINCT {CALL}) AS n") == [[3]]
        made = "apoc.create.vNode(['G'], {of: e.name})"
        assert run(CARED + f"RETURN count({made}) AS n, count(DISTINCT {made}) AS d") == [[3, 2]]
        assert run(CARED + f"WITH {made} AS g RETURN count(g), count(DISTINCT g)") == [[3, 2]]
        assert run(CARED + f"WITH {CALL} AS r RETURN count(r), count(DISTINCT r)") == [[3, 3]]
        assert sorted(n["properties"]["of"] for (n,) in run(CARED + f"RETURN DISTINCT {made}")) == [
            "ada",
            "bo",
        ]

    def test_an_end_an_optional_match_did_not_bind_makes_none(self, run):
        rows = run(
            "MATCH (p:Pet) OPTIONAL MATCH (p)-[:OF_BREED]->(b:Breed) "
            "RETURN p.name, apoc.create.vRelationship(p, 'IS', {}, b) AS r, "
            "apoc.create.vRelationship(p, 'IS', {}, b) IS NULL ORDER BY p.id"
        )
        assert [(n, r is None, null) for n, r, null in rows] == [
            ("rex", False, False),
            ("fido", False, False),
            ("tom", True, True),
        ]


class TestVirtualNodes:
    def test_a_node_of_its_labels_and_values(self, run):
        ((n,),) = run("RETURN apoc.create.vNode(['Team', 'Shift'], {name: 'days', size: 3}) AS n")
        assert n == {
            "id": n["id"],
            "label": "Team",
            "labels": ["Team", "Shift"],
            "tableLabel": "",
            "properties": {"name": "days", "size": 3},
            "virtual": True,
        }
        assert -(2**53) <= n["id"] <= -(2**52)
        assert run.registered == {}

    def test_no_labels_and_no_properties(self, run):
        ((n, m),) = run(
            "RETURN apoc.create.vNode([], {}) AS n, apoc.create.vNode(['A'], null) AS m"
        )
        assert (n["labels"], n["properties"], m["properties"]) == ([], {}, {})

    def test_a_null_property_is_none(self, run):
        ((n,),) = run("RETURN apoc.create.vNode(['A'], {a: null, b: 1}) AS n")
        assert n["properties"] == {"b": 1}

    def test_from_parameters(self, run):
        rows = run(
            "RETURN apoc.create.vNode($labels, $props) AS n",
            {"labels": ["A", "B"], "props": {"x": 1, "y": "b"}},
        )
        assert (rows[0][0]["labels"], rows[0][0]["label"]) == (["A", "B"], "A")
        assert rows[0][0]["properties"] == {"x": 1, "y": "b"}
        rows = run(
            "RETURN apoc.create.vNode($l, {a: $a, b: $b, c: $c, d: $d}) AS n",
            {"l": ["A"], "a": 1, "b": "x", "c": 1.5, "d": True},
        )
        assert rows[0][0]["properties"] == {"a": 1, "b": "x", "c": 1.5, "d": True}

    def test_from_another_nodes_labels_and_properties(self, run):
        ((n,),) = run(
            "MATCH (p:Pet) WHERE p.id = 1 RETURN apoc.create.vNode(labels(p), properties(p)) AS n"
        )
        assert (n["labels"], n["properties"]) == (["Pet"], {"id": 1, "name": "rex", "breed_id": 7})

    def test_read_on_after_a_with(self, run):
        rows = run(
            "WITH apoc.create.vNode(['Team'], {name: 'days', size: 3}) AS n "
            "RETURN n.name, n.size, labels(n), n.nothing, id(n), n"
        )
        name, size, labels, nothing, number, n = rows[0]
        assert (name, size, labels, nothing) == ("days", 3, ["Team"], None)
        assert number == n["id"]

    def test_read_where_it_is_made(self, run):
        rows = run("RETURN apoc.create.vNode(['Team'], {name: 'days'}).name AS name")
        assert rows == [["days"]]

    def test_an_end_is_a_virtual_node(self, run):
        rows = run(
            "MATCH (p:Pet)-[:OF_BREED]->(b:Breed) "
            "WITH p, apoc.create.vNode(['Group'], {of: b.name}) AS g "
            "RETURN p, g, apoc.create.vRelationship(p, 'IN', {}, g) AS r ORDER BY p.id"
        )
        assert [(r["start"], r["end"]) for _, _, r in rows] == [
            (p["id"], g["id"]) for p, g, _ in rows
        ]
        assert len({g["id"] for _, g, _ in rows}) == 1  # one group, drawn once
        assert rows[0][2]["endNode"] == rows[0][1]

    def test_both_ends_made_in_the_call(self, run):
        ((r,),) = run(
            "RETURN apoc.create.vRelationship(apoc.create.vNode(['A'], {name: 'a'}), 'R', "
            "{w: 1.5}, apoc.create.vNode(['B'], {name: 'b'})) AS r"
        )
        assert _ends(r) == ("a", "b")
        assert r["properties"] == {"w": 1.5}

    def test_from_a_node_with_some_of_its_properties(self, run):
        rows = run(
            "MATCH (p:Pet) RETURN apoc.create.virtual.fromNode(p, ['breed_id', 'nothing']) AS n, p "
            "ORDER BY p.id"
        )
        assert [n["properties"] for n, _ in rows] == [{"breed_id": 7}, {"breed_id": 7}, {}]
        assert [(n["label"], n["labels"]) for n, _ in rows] == [("Pet", ["Pet"])] * 3
        # Its own number, and two nodes with the same values are two.
        assert len({n["id"] for n, _ in rows} | {p["id"] for _, p in rows}) == 6

    def test_in_lists_and_maps(self, run):
        ((nodes, mixed, held),) = run(
            CARED + "WHERE a.id = 100 WITH p, e, apoc.create.vNode(['A'], {x: 1}) AS v "
            f"RETURN [p, v] AS nodes, [p, {CALL}, 1] AS mixed, {{r: {CALL}, v: v}} AS held"
        )
        assert [n["label"] for n in nodes] == ["Pet", "A"]
        assert mixed[1]["type"] == "CARED_FOR_BY"
        assert mixed[2] == 1
        assert held["v"] == nodes[1]
        assert held["r"]["identity"] == mixed[1]["identity"]
        assert isinstance(held["r"]["identity"], int)

    def test_bolt_sends_each_as_any_other(self, run):
        for row in run(CARED + f"RETURN {CALL} AS r, apoc.create.vNode(['A', 'B'], {{}}) AS n"):
            for value in row:
                assert packstream.pack(value)

    def test_an_engine_that_embeds_an_object_as_its_text(self):
        """Trino holds a JSON object a WITH carried as text, and embeds it as that text."""
        node = {
            "id": 'provisa:virtual:node:{"labels": ["A"]}',
            "virtual": True,
            "label": "A",
            "labels": '["A"]',
            "tableLabel": "",
            "properties": '{"x": 1}',
        }
        edge = {
            "identity": 'provisa:virtual:rel:{"type": "R"}',
            "virtual": True,
            "start": node["id"],
            "end": node["id"],
            "type": "R",
            "properties": "{}",
            "startNode": json.dumps(node),
            "endNode": json.dumps(node),
        }
        (row,) = assemble_rows([{"r": json.dumps(edge)}], {"r": GraphVarKind.EDGE})
        made = to_serializable(row["r"])
        assert made["startNode"]["properties"] == {"x": 1}
        assert made["startNode"]["labels"] == ["A"]
        assert made["start"] == made["startNode"]["id"] < 0


class TestPathElements:
    def test_nodes_and_relationships_in_turn(self, run):
        ((found,),) = run(
            "MATCH q = (p:Pet)-[:HAS]->(a:Assignment)-[:TO]->(e:Employee) WHERE a.id = 100 "
            "RETURN apoc.path.elements(q) AS found"
        )
        assert [e.get("label") or e["type"] for e in found] == [
            "Pet", "HAS", "Assignment", "TO", "Employee",
        ]  # fmt: skip
        assert found[1]["startNode"]["id"] == found[0]["id"]

    def test_carried_and_unwound(self, run):
        rows = run(
            "MATCH q = (p:Pet)-[:HAS]->(a:Assignment) WHERE a.id = 100 "
            "WITH q WITH apoc.path.elements(q) AS found UNWIND found AS e RETURN e"
        )
        assert [e.get("label") or e["type"] for (e,) in rows] == ["Pet", "HAS", "Assignment"]

    def test_of_anything_else_is_refused(self, run):
        with pytest.raises(CypherTranslateError, match="takes a path the statement has bound"):
            run("MATCH (p:Pet) RETURN apoc.path.elements(p) AS e")


class TestProcedures:
    def test_a_call_in_a_statement(self, run):
        rows = run(
            CARED + "CALL apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) YIELD rel "
            "RETURN p, e, rel ORDER BY a.id"
        )
        assert [_ends(r) for _, _, r in rows] == [("rex", "ada"), ("fido", "ada"), ("rex", "bo")]
        assert rows[0][2] == run(CARED + f"RETURN {CALL} AS r ORDER BY a.id")[0][0]

    def test_its_where_filters(self, run):
        rows = run(
            CARED + "CALL apoc.create.vRelationship(p, 'C', {duty: a.duty}, e) YIELD rel AS r "
            "WHERE a.duty = 'feed' RETURN p.name, r"
        )
        assert [(n, r["properties"]) for n, r in rows] == [("fido", {"duty": "feed"})]

    @pytest.mark.parametrize("end", ["", " YIELD node", " YIELD node RETURN node"])
    def test_alone(self, run, end):
        call = f"CALL apoc.create.vNode(['A'], {{x: 1}}){end}"
        assert parse_command_call(call, {}) is None
        ((n,),) = run(call)
        assert (n["labels"], n["properties"]) == (["A"], {"x": 1})

    def test_vnodes_makes_one_for_each_map(self, run):
        rows = run("CALL apoc.create.vNodes(['A'], [{x: 1}, {x: 2, y: 'b'}]) YIELD node")
        assert [n["properties"] for (n,) in rows] == [{"x": 1}, {"x": 2, "y": "b"}]
        assert len({n["id"] for (n,) in rows}) == 2

    def test_another_column_is_refused(self):
        with pytest.raises(CypherParseError, match="yields rel"):
            parse_cypher(CARED + "CALL apoc.create.vRelationship(p, 'C', {}, e) YIELD r RETURN r")


class TestItIsNoWrite:
    @pytest.mark.parametrize(
        "statement",
        [
            CARED + f"RETURN p, e, {CALL} AS r",
            CARED + "CALL apoc.create.vRelationship(p, 'C', {}, e) YIELD rel RETURN rel",
            "CALL apoc.create.vNode(['A'], {})",
        ],
    )
    def test_a_read_that_makes_one_writes_nothing(self, statement):
        assert not writes_in(statement)
        assert not has_write_clause(statement)
        assert not parse_cypher_statement(statement).writes

    def test_a_write_that_returns_one_is_still_a_write(self):
        statement = "CREATE (n:Note {id: 1}) RETURN n, apoc.create.vNode(['A'], {}) AS v"
        assert writes_in(statement)
        ast = parse_cypher_statement(statement)
        assert len(ast.writes) == 1
        assert ast.return_clause is not None
        assert [i.alias or i.name for i in ast.return_clause.items] == ["n", "v"]


class TestRefusals:
    def test_an_end_that_is_no_node(self, run):
        with pytest.raises(CypherTranslateError, match="its to is a node the statement has bound"):
            run("MATCH (p:Pet) RETURN apoc.create.vRelationship(p, 'R', {}, p.name) AS r")

    def test_the_arguments_it_takes(self, run):
        with pytest.raises(CypherTranslateError, match=r"takes \(from, relType, props, to\)"):
            run("MATCH (p:Pet) RETURN apoc.create.vRelationship(p, 'R', p) AS r")


class TestInAGraphSession:
    """Beside the caller's own graph session (REQ-2176): its nodes are ends as any other, a
    statement that writes answers with one, and the session holds nothing of it."""

    def _session(self, monkeypatch):
        from tests.unit.ephemeral_harness import Session

        s = Session(monkeypatch, {})
        s.run("CREATE (:Person {name: 'ann'})-[:KNOWS]->(:Person {name: 'bo'})")
        return s

    def test_its_nodes_are_ends(self, monkeypatch):
        s = self._session(monkeypatch)
        tables = sorted(s.session.tables)
        (row,) = s.run(
            "MATCH (a:Person)-[:KNOWS]->(b:Person) "
            "RETURN a, b, apoc.create.vRelationship(a, 'MET', {of: b.name}, b) AS r"
        )
        assert (row["r"]["start"], row["r"]["end"]) == (row["a"]["id"], row["b"]["id"])
        assert (row["r"]["type"], row["r"]["properties"]) == ("MET", {"of": "bo"})
        assert sorted(s.session.tables) == tables
        assert s.run("MATCH ()-[r]->() RETURN type(r) AS t") == [{"t": "KNOWS"}]

    def test_a_statement_that_writes_answers_with_one(self, monkeypatch):
        s = self._session(monkeypatch)
        answered = s.run(
            "MATCH (a:Person {name: 'ann'}) CREATE (c:Person {name: 'cy'}) "
            "RETURN c, apoc.create.vRelationship(a, 'MET', {}, c) AS r, "
            "apoc.create.vNode(['Tag'], {of: c.name}) AS v"
        )
        (row,) = answered.rows
        assert row["r"]["end"] == row["c"]["id"]
        assert row["r"]["virtual"] is True
        assert row["v"]["properties"] == {"of": "cy"}
        assert s.run("MATCH (n) RETURN count(n) AS n") == [{"n": 3}]
        assert s.run("MATCH ()-[r]->() RETURN count(r) AS n") == [{"n": 1}]
