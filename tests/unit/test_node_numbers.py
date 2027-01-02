# Copyright (c) 2026 Kenneth Stott
# Canary: c81f4d07-52be-4e39-a6d3-90f7b2e41c58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""id(n) is the node's registered number wherever a statement says it (REQ-394)."""

# Requirements: REQ-394, REQ-2176, REQ-2448

from __future__ import annotations

from dataclasses import replace

import pytest

from provisa.gql.translator_types import NODE_NUMBER
from provisa.graph_analytics import node_numbers, nodes
from tests.unit.test_gds_procedures import (  # noqa: F401 -- fixtures
    _known,
    _node,
    cypher,
    reads,
    session_of,
    state,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
async def ask(state, cypher, reads):  # noqa: F811
    """A read as the analyst: its rows. No node's number is its key: others are registered first."""
    await nodes.ids_of(state, [f"Filler|{i}" for i in range(20)])
    reads.execute("CREATE TABLE pg.public.owners (id INTEGER, name VARCHAR)")
    reads.execute("INSERT INTO pg.public.owners VALUES (1, 'ann'), (2, 'bob')")
    reads.execute("CREATE TABLE pg.public.codes (id VARCHAR, name VARCHAR)")
    reads.execute("INSERT INTO pg.public.codes VALUES ('a|b', 'x'), ('e:foo', 'y'), ('7', 'z')")
    owner = _node("Owner", "owners", 3, ["name"])
    code = _node("Code", "codes", 4, ["name"])
    stay = replace(
        _node("Stay", "stays", 5, ["pet", "day", "name"]),
        id_column="pet",
        pk_columns=["pet", "day"],
        key_columns=("pet", "day"),
        properties={c: c for c in ("pet", "day", "name")},
        physical_properties={c: c for c in ("pet", "day", "name")},
        property_types=(("pet", "integer"), ("day", "integer")),
    )
    graph = cypher.graphs["analyst"]
    graph.nodes["Pet"].property_types = (("id", "integer"),)
    code.property_types = (("id", "text"),)
    graph.nodes.update(Owner=owner, Code=code, Stay=stay)
    graph.nodes_by_table.update({k: [k] for k in graph.nodes})

    async def run(query: str, role: str = "analyst", **params) -> list[dict]:
        columns, rows, _ = await cypher.execute(query, params, role, roles=[role])
        return [dict(zip(columns, r)) for r in rows]

    return run


async def _ids(state) -> dict[str, int]:  # noqa: F811
    return {identity: i for i, identity in (await _known(state)).items()}


async def _id(state, identity: str) -> int:  # noqa: F811
    return (await nodes.ids_of(state, [identity]))[identity]


class TestReturned:
    @pytest.mark.parametrize("label", ["Pet", "Code", "Stay", "Owner"])
    async def test_it_is_the_number_the_returned_node_carries(self, ask, state, label):  # noqa: F811
        rows = await ask(f"MATCH (n:{label}) RETURN id(n) AS i, n")
        assert rows and all(r["i"] == r["n"]["id"] for r in rows)
        assert all(i > 20 for i in (r["i"] for r in rows))

    async def test_nodes_of_two_labels_with_one_key_have_two_numbers(self, ask):
        rows = await ask("MATCH (n) RETURN id(n) AS i, n")
        assert all(r["i"] == r["n"]["id"] for r in rows)
        assert len({r["i"] for r in rows}) == len(rows) == 14

    async def test_a_plain_return_reads_no_other_statement(self, ask, cypher):  # noqa: F811
        await ask("MATCH (n:Pet) RETURN id(n) AS i")
        assert cypher.internal == []

    async def test_in_a_list_a_map_and_a_comprehension(self, ask, state, cypher):  # noqa: F811
        (row,) = await ask(
            "MATCH (a:Pet {name: 'rex'})-[:TREATED_BY]->(v:Vet) "
            "RETURN collect(id(a)) AS c, {id: id(a), name: a.name} AS m, [id(a), id(v)] AS l, "
            "[x IN collect(v) | id(x)] AS w, elementId(a) AS e"
        )
        ids = await _ids(state)
        rex, ada = ids["Pet|1"], ids["Vet|10"]
        assert row == {
            "c": [rex],
            "m": {"id": rex, "name": "rex"},
            "l": [rex, ada],
            "w": [ada],
            "e": str(rex),
        }
        assert cypher.internal == []

    async def test_grouped_distinct_union_and_null(self, ask, state):  # noqa: F811
        rows = await ask("MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) RETURN id(v) AS i, count(*) AS c")
        ids = await _ids(state)
        assert {r["i"]: r["c"] for r in rows} == {ids["Vet|10"]: 2, ids["Vet|11"]: 2}
        rows = await ask("MATCH (p:Pet) RETURN id(p) AS i UNION MATCH (v:Vet) RETURN id(v) AS i")
        assert len(rows) == 6
        rows = await ask(
            "MATCH (p:Pet) OPTIONAL MATCH (p)-[:SEES]->(v:Vet) RETURN p.name AS n, id(v) AS i"
        )
        assert {r["n"]: r["i"] for r in rows} == {
            "rex": ids["Vet|11"],
            "fido": None,
            "tom": None,
            "kit": None,
        }


class TestCompared:
    @pytest.mark.parametrize(
        ("label", "identity"),
        [("Pet", "Pet|3"), ("Code", "Code|a|b"), ("Code", "Code|e:foo"), ("Stay", "Stay|1|2")],
    )
    @pytest.mark.parametrize("pattern", ["(n:{})", "(n)"])
    async def test_it_finds_the_one_node_by_its_key(
        self,
        ask,
        state,  # noqa: F811
        cypher,  # noqa: F811
        label,
        identity,
        pattern,
    ):
        wanted = await _id(state, identity)
        before = await _ids(state)
        match = pattern.format(label)
        for test in ("id(n) = $p", "$p = id(n)", "id(n) IN [$p, null, -4, 'x']", "id(n) IN $l"):
            rows = await ask(f"MATCH {match} WHERE {test} RETURN n", p=wanted, l=[wanted, 10**30])
            assert [r["n"]["id"] for r in rows] == [wanted], test
        rows = await ask(f"MATCH {match} WHERE id(n) = {wanted} RETURN n")
        assert [r["n"]["id"] for r in rows] == [wanted]
        rows = await ask(f"MATCH {match} WHERE elementId(n) = $p RETURN n", p=str(wanted))
        assert [r["n"]["id"] for r in rows] == [wanted]
        assert cypher.internal == []
        assert await _ids(state) == before  # nothing was registered to find it

    async def test_each_table_is_asked_by_its_key(self, ask, state, cypher):  # noqa: F811
        wanted = await _id(state, "Pet|3")
        await ask("MATCH (n:Pet) WHERE id(n) = $p AND n.name <> $q RETURN n.name", p=wanted, q="x")
        assert 'WHERE n."id" = 3 AND' in cypher.sql[-1]
        await ask("MATCH (n) WHERE id(n) = $p RETURN id(n)", p=wanted)
        assert 'AS _pet WHERE "id" = 3' in cypher.sql[-1]
        assert cypher.sql[-1].count("WHERE FALSE") == 4, cypher.sql[-1]

    async def test_a_key_is_no_id(self, ask):
        assert await ask("MATCH (n:Pet) WHERE id(n) = 1 RETURN n") == []
        assert await ask("MATCH (n) WHERE id(n) IN [1, 2, 10] RETURN n") == []

    async def test_what_is_not_the_node(self, ask, state):  # noqa: F811
        rex = await _id(state, "Pet|1")
        for test in ("id(n) <> $p", "NOT id(n) = $p", "NOT id(n) IN [$p, 9999]"):
            rows = await ask(f"MATCH (n:Pet) WHERE {test} RETURN n.name AS n ORDER BY n", p=rex)
            assert [r["n"] for r in rows] == ["fido", "kit", "tom"], test
        assert len(await ask("MATCH (n:Pet) WHERE id(n) <> 9999 RETURN n")) == 4
        assert await ask("MATCH (n:Pet) WHERE NOT id(n) IN [9999, null] RETURN n") == []
        assert await ask("MATCH (n:Pet) WHERE id(n) = $p RETURN n", p=None) == []

    async def test_returned_a_comparison_is_its_answer(self, ask, state):  # noqa: F811
        rex = await _id(state, "Pet|1")
        rows = await ask(
            "MATCH (p:Pet) OPTIONAL MATCH (p)-[:SEES]->(v) "
            "RETURN p.name AS n, id(p) = $p AS b, id(v) = 9999 AS v ORDER BY n",
            p=rex,
        )
        assert [(r["n"], r["b"], r["v"]) for r in rows] == [
            ("fido", False, None),
            ("kit", False, None),
            ("rex", True, False),
            ("tom", False, None),
        ]

    async def test_another_nodes_id(self, ask):
        rows = await ask("MATCH (a:Pet), (b:Pet) WHERE id(a) = id(b) RETURN a.name AS a")
        assert len(rows) == 4
        rows = await ask("MATCH (a:Pet), (b) WHERE id(a) = id(b) RETURN a.name AS a, b")
        assert len(rows) == 4
        assert len(await ask("MATCH (a:Pet), (b:Pet) WHERE id(a) <> id(b) RETURN a.name")) == 12

    async def test_a_value_of_each_row(self, ask, state, cypher):  # noqa: F811
        rex, bob = await _id(state, "Pet|1"), await _id(state, "Owner|2")
        rows = await ask(
            "UNWIND [1, 9999, $a, $b] AS x MATCH (n) WHERE id(n) = x RETURN n.name AS n, x",
            a=rex,
            b=bob,
        )
        assert {(r["n"], r["x"]) for r in rows} == {("rex", rex), ("bob", bob)}
        assert cypher.internal == []

    async def test_a_value_made_from_one_of_each_row(self, ask, state):  # noqa: F811
        rex, bob = await _id(state, "Pet|1"), await _id(state, "Owner|2")
        by_index = await ask(
            f"UNWIND [0, 1] AS i MATCH (n) WHERE id(n) = [{rex}, {bob}][i] RETURN n.name AS n, i"
        )
        assert {(r["n"], r["i"]) for r in by_index} == {("rex", 0), ("bob", 1)}
        by_sum = await ask(
            "UNWIND $xs AS x MATCH (n) WHERE id(n) = x + 1 RETURN n.name AS n",
            xs=[rex - 1, bob - 1],
        )
        assert {r["n"] for r in by_sum} == {"rex", "bob"}

    async def test_a_value_the_engine_makes(self, ask, state):  # noqa: F811
        rex = await _id(state, "Pet|1")
        rows = await ask("MATCH (n:Pet) WHERE id(n) = toInteger($p) + 1 RETURN n", p=str(rex - 1))
        assert [r["n"]["id"] for r in rows] == [rex]

    async def test_a_relationships_end_and_a_subquery(self, ask, state):  # noqa: F811
        rex, bo = await _id(state, "Pet|1"), await _id(state, "Vet|11")
        rows = await ask(
            "MATCH (a:Pet)-[r:TREATED_BY]->(v) WHERE id(startNode(r)) = $p RETURN v.name AS v",
            p=rex,
        )
        assert rows == [{"v": "ada"}]
        rows = await ask(
            "MATCH (n:Pet) WHERE EXISTS { MATCH (n)-[:TREATED_BY]->(v:Vet) WHERE id(v) = $p } "
            "RETURN n.name AS n ORDER BY n",
            p=bo,
        )
        assert [r["n"] for r in rows] == ["kit", "tom"]

    async def test_a_node_the_caller_may_not_read(self, ask, state):  # noqa: F811
        tom = await _id(state, "Pet|3")
        assert await ask("MATCH (n:Pet) WHERE id(n) = $p RETURN n", "dog_reader", p=tom) == []
        assert await ask("MATCH (n) WHERE id(n) = $p RETURN n", "dog_reader", p=tom) == []


class TestAnywhereElse:
    async def test_ordered_by_it(self, ask, state):  # noqa: F811
        for name in ("Pet|4", "Vet|11", "Pet|2"):
            await _id(state, name)
        rows = await ask("MATCH (n:Pet) RETURN n.name AS name, id(n) AS i ORDER BY id(n)")
        assert [r["name"] for r in rows][:2] == ["kit", "fido"]
        assert [r["i"] for r in rows] == sorted(r["i"] for r in rows)
        rows = await ask("MATCH (n:Pet) RETURN id(n) AS i ORDER BY i DESC LIMIT 2")
        ids = [i for k, i in (await _ids(state)).items() if k.startswith("Pet|")]
        assert [r["i"] for r in rows] == sorted(ids, reverse=True)[:2]
        rows = await ask("MATCH (n:Pet) RETURN DISTINCT id(n) AS i ORDER BY id(n)")
        assert [r["i"] for r in rows] == sorted(ids)
        rows = await ask("MATCH (n:Pet) RETURN n.species AS s, count(*) AS c ORDER BY s")
        assert len(rows) == 2
        rows = await ask("MATCH (n:Pet) RETURN n, count(*) AS c ORDER BY id(n)")
        assert [r["n"]["id"] for r in rows] == sorted(ids)

    async def test_grouped_by_what_is_made_of_it(self, ask, state):  # noqa: F811
        rows = await ask(
            "MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) "
            "RETURN id(v) AS i, id(v) + 1 AS y, count(*) AS c, max(id(p)) AS m ORDER BY id(v)"
        )
        ids = await _ids(state)
        vets = sorted([ids["Vet|10"], ids["Vet|11"]])
        assert [(r["i"], r["y"], r["c"]) for r in rows] == [(v, v + 1, 2) for v in vets]
        most = {ids["Vet|10"]: max(ids["Pet|1"], ids["Pet|2"])}
        assert {r["i"]: r["m"] for r in rows if r["i"] in most} == most

    async def test_less_than_another(self, ask):
        rows = await ask("MATCH (a:Pet), (b) WHERE id(a) < id(b) RETURN id(a) AS a, id(b) AS b")
        assert rows and all(r["a"] < r["b"] for r in rows)

    async def test_computed_and_carried(self, ask, state):  # noqa: F811
        rows = await ask(
            "MATCH (n:Pet) WITH n, id(n) AS x WHERE x > 0 "
            "RETURN n, x, x + 1 AS y, toString(id(n)) + '!' AS s, [id(n), 5] AS l"
        )
        assert len(rows) == 4
        for r in rows:
            i = r["n"]["id"]
            assert (r["x"], r["y"], r["s"], r["l"]) == (i, i + 1, f"{i}!", [i, 5])
        (row,) = await ask("MATCH (n:Pet) RETURN max(id(n)) AS m, count(id(n)) AS c")
        ids = [i for k, i in (await _ids(state)).items() if k.startswith("Pet|")]
        assert row == {"m": max(ids), "c": 4}

    async def test_against_a_column(self, ask, state, reads):  # noqa: F811
        rex = await _id(state, "Pet|1")
        reads.execute(f"UPDATE pg.public.pets SET vet_id = {rex} WHERE id = 2")
        rows = await ask(
            "MATCH (a:Pet), (b:Pet) WHERE id(a) = b.vet_id RETURN a.name AS a, b.name AS b"
        )
        assert rows == [{"a": "rex", "b": "fido"}]

    async def test_every_page_of_a_capped_role(self, ask, state, cypher):  # noqa: F811
        state.roles["analyst"]["max_rows"] = 3
        rows = await ask("MATCH (n) RETURN id(n) + 0 AS i")
        assert len({r["i"] for r in rows}) == len(rows) == 14
        assert len(cypher.internal) == 5

    async def test_only_a_statement_that_holds_no_number_is_kept(self, ask, cypher, state):  # noqa: F811
        from provisa.cypher.parser import parse_cypher
        from provisa.gql.translator import cypher_to_sql
        from provisa.graph_analytics import node_numbers

        graph = cypher.graphs["analyst"]
        for query, kept in (
            ("MATCH (n:Pet) RETURN id(n)", True),
            ("MATCH (a:Pet), (b:Pet) WHERE id(a) = id(b) RETURN a", True),
            ("MATCH (n:Pet) WHERE id(n) = $p RETURN n", False),
            ("MATCH (n:Pet) RETURN n ORDER BY id(n)", False),
        ):
            tree, ordered, _ = cypher_to_sql(parse_cypher(query, graph), graph, {"p": 1})
            put = await node_numbers.put(tree, state, "analyst", graph, ordered, {"p": 1})
            assert put.kept is kept, query


@pytest.mark.parametrize(
    "asked",
    [
        "RETURN id(o) AS id ORDER BY id(o) DESC",
        "WHERE id(o) < 9 RETURN o.status",
        "RETURN id(o) % 2, count(*)",
        "RETURN elementId(o) AS e ORDER BY e",
    ],
)
async def test_every_statement_it_makes_is_one_governance_reads(monkeypatch, asked):
    """The read of the nodes a number can be of, and the statement their numbers are joined to, are
    each governed as the tree they are."""
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.compiler.stage2 import governed_tree
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql
    from provisa.graph_analytics import node_numbers
    from provisa.pgwire.governed_plan import role_governance
    from provisa.api.role_surface import role_surface
    from tests.unit.test_polly_graph_cypher import _state

    shop = _state()
    surface = role_surface(shop, "analyst")
    assert surface is not None
    gov = role_governance(shop, surface, "analyst")
    read = []

    async def rows(tree, _values, _role, _state):
        read.append(governed_tree(tree.copy(), gov))
        return [("Shop:Orders|1",)]

    async def ids_of(_state, identities):
        return {i: 7 for i in identities}

    monkeypatch.setattr(node_numbers, "rows", rows)
    monkeypatch.setattr(nodes, "ids_of", ids_of)
    label_map = _build_label_map(surface.context, "analyst", shop)
    tree, ordered, _ = cypher_to_sql(parse_cypher(f"MATCH (o:Shop:Orders) {asked}"), label_map, {})
    semantic = make_semantic_sql(tree, surface.context)
    put = await node_numbers.put(semantic, shop, "analyst", label_map, ordered, {})
    assert len(read) == 1
    governed_tree(put.tree, gov)


@pytest.mark.parametrize(
    "asked",
    [
        "gds.util.asNode(7)",
        "gds.util.asNodes([7, 8])",
        "[n IN gds.util.asNodes([7, 8]) | n.status]",
        "size(gds.util.asNodes([]))",
    ],
)
async def test_the_nodes_of_ids_are_put_as_governance_reads_them(monkeypatch, asked):
    """REQ-2448, REQ-005: a role with a row limit has the list bounded, never refused."""
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.api.role_surface import role_surface
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.compiler.stage2 import governed_tree
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql
    from provisa.graph_analytics import as_node
    from provisa.pgwire.governed_plan import role_governance
    from tests.unit.test_polly_graph_cypher import _state

    shop = _state()
    surface = role_surface(shop, "analyst")
    assert surface is not None

    async def nodes_of(_state, _role, ids):
        return {
            i: {"id": f"Shop:Orders|{i}", "label": "Shop:Orders", "properties": {}} for i in ids
        }

    monkeypatch.setattr(nodes, "nodes_of", nodes_of)
    label_map = _build_label_map(surface.context, "analyst", shop)
    tree, _, _ = cypher_to_sql(parse_cypher(f"RETURN {asked} AS n"), label_map, {})
    put = await as_node.put(make_semantic_sql(tree, surface.context), "analyst", shop, [])
    governed = governed_tree(put, role_governance(shop, surface, "analyst")).sql("postgres")
    assert "asnode" not in governed.lower()
    if "[n IN" in asked or asked.startswith("gds.util.asNodes"):
        assert "ORDER BY" in governed and "LIMIT 100" in governed


class TestInAWritesWhere:
    """REQ-394: the WHERE of a DELETE or SET of a model node takes id(n) as a read's does, and so
    does the WHERE of the MATCH a relationship CREATE joins its ends from (REQ-665)."""

    @pytest.fixture
    def write(self, ask, state, cypher, reads, monkeypatch):  # noqa: F811
        """A write as the analyst, through ``governed_statement``, its statement run on DuckDB
        in the pipeline's place; how many rows it wrote."""
        from types import SimpleNamespace

        from provisa.api.rest.graph_write import governed_statement
        from provisa.compiler import sql_rewrite
        from provisa.cypher.write_translator import (
            WriteTranslator,
            parse_cypher_write,
            written,
        )
        from provisa.pgwire import _pipeline
        from provisa.transpiler.transpile import transpile_to_duckdb

        cypher.wrote = []
        roles: list[str] = []

        async def plan(statement, role, **_):
            assert role == roles[-1]
            return statement

        async def run_plan(statement, _state):
            sql = statement.tree.sql(dialect="postgres")
            cypher.wrote.append(sql)
            cur = reads.execute(transpile_to_duckdb(sql, generated=False), list(statement.params))
            return SimpleNamespace(column_names=[], rows=[], rowcount=cur.fetchone()[0])

        monkeypatch.setattr(_pipeline, "_govern_and_route_compiled", plan)
        monkeypatch.setattr(_pipeline, "_execute_plan", run_plan)
        monkeypatch.setattr(sql_rewrite, "make_semantic_sql", lambda tree, _ctx: tree)

        async def run(query: str, role: str = "analyst", **params) -> int:
            counts = []
            roles.append(role)
            graph = cypher.graphs[role]

            async def one(statement, bound):
                done = await governed_statement(statement, bound, role, state, graph)
                counts.append(done.rowcount)
                return [], [], done.rowcount

            async def read(query: str, values: dict):
                columns, rows, _ = await cypher.execute(query, values, role, roles=[role])
                return columns, rows

            await written(parse_cypher_write(query), WriteTranslator(graph), params, read, one)
            return sum(counts)

        return run

    @staticmethod
    def _names(reads, table: str = "pets") -> list:  # noqa: F811
        return [r[0] for r in reads.execute(f"SELECT name FROM pg.public.{table}").fetchall()]

    @pytest.mark.parametrize(
        ("label", "table", "identity", "left"),
        [
            ("Pet", "pets", "Pet|3", {"rex", "fido", "kit"}),
            ("Code", "codes", "Code|a|b", {"y", "z"}),
            ("Code", "codes", "Code|e:foo", {"x", "z"}),
            ("Stay", "stays", "Stay|1|2", {5, 7}),
        ],
    )
    @pytest.mark.parametrize(
        "test",
        ["id(n) = $p", "$p = id(n)", "id(n) IN [$p, 9999]", "elementId(n) = toString($p)"],
    )
    async def test_a_delete_is_of_the_one_node(
        self,
        write,
        state,  # noqa: F811
        cypher,  # noqa: F811
        reads,  # noqa: F811
        label,
        table,
        identity,
        left,
        test,
    ):
        wanted = await _id(state, identity)
        assert await write(f"MATCH (n:{label}) WHERE {test} DELETE n", p=wanted) == 1
        assert set(self._names(reads, table)) == left
        assert len(cypher.wrote) == 1

    async def test_a_set_binds_its_own_values_beside_it(self, write, state, cypher, reads):  # noqa: F811
        tom = await _id(state, "Pet|3")
        query = "MATCH (n:Pet {species: $s}) WHERE id(n) = $p AND n.vet_id = $v SET n.name = $x"
        assert await write(query, s="cat", p=tom, v=11, x="tim") == 1
        assert set(self._names(reads)) == {"rex", "fido", "tim", "kit"}
        assert cypher.internal == []  # found by its key: no table is read for it
        assert await write("MATCH (n:Pet) WHERE id(n) = $p SET n.vet_id = $p", p=tom) == 1
        assert reads.execute("SELECT vet_id FROM pg.public.pets WHERE id = 3").fetchone() == (tom,)

    async def test_a_number_that_is_no_node_of_the_label_writes_nothing(self, write, state, reads):  # noqa: F811
        vet, code = await _id(state, "Vet|10"), await _id(state, "Code|7")
        for number in (1, 3, 9999, -3, vet, code, None):
            assert await write("MATCH (n:Pet) WHERE id(n) = $p DELETE n", p=number) == 0
        for number in (7, -7):
            assert await write("MATCH (n:Code) WHERE id(n) = $p DELETE n", p=number) == 0
        assert len(self._names(reads)) == 4
        assert await write("MATCH (n:Pet) WHERE id(n) IN $p DELETE n", p=[]) == 0

    async def test_with_not_and_or(self, write, state, reads):  # noqa: F811
        rex = await _id(state, "Pet|1")
        assert await write("MATCH (n:Pet) WHERE id(n) = $p OR n.name = 'kit' DELETE n", p=rex) == 2
        assert set(self._names(reads)) == {"fido", "tom"}
        fido = await _id(state, "Pet|2")
        assert await write("MATCH (n:Pet) WHERE NOT id(n) = $p DELETE n", p=fido) == 1
        assert self._names(reads) == ["fido"]
        assert await write("MATCH (n:Pet) WHERE id(n) <> $p DELETE n", p=fido) == 0

    @pytest.mark.parametrize(
        ("test", "kept"),
        [
            ("id(n) < $p", lambda i, p: i >= p),
            ("id(n) >= $p AND n.species = 'cat'", None),
            ("id(n) % 2 = 0", lambda i, p: i % 2 != 0),
            ("NOT id(n) > $p", lambda i, p: i > p),
            ("id(n) = n.vet_id + 0", lambda i, p: True),
            ("id(n) + 0 = $p OR id(n) = $p", lambda i, p: i != p),
        ],
    )
    @pytest.mark.parametrize("cap", [None, 1])
    async def test_any_other_use_is_of_the_nodes_it_is_true_of(
        self,
        write,
        ask,
        state,  # noqa: F811
        cypher,  # noqa: F811
        reads,  # noqa: F811
        test,
        kept,
        cap,
    ):
        rows = await ask("MATCH (n:Pet) RETURN id(n) AS i, n.name AS name, n.species AS s")
        middle = sorted(r["i"] for r in rows)[2]
        if cap is not None:
            state.roles["analyst"]["max_rows"] = cap  # a capped role's write is never cut
        left = {
            r["name"]
            for r in rows
            if (kept(r["i"], middle) if kept else not (r["i"] >= middle and r["s"] == "cat"))
        }
        wrote = await write(f"MATCH (n:Pet) WHERE {test} DELETE n", p=middle)
        assert (wrote, set(self._names(reads))) == (4 - len(left), left)
        assert len(cypher.wrote) == 1

    async def test_any_other_use_over_a_compound_key(self, write, ask, reads):  # noqa: F811
        rows = await ask("MATCH (n:Stay) RETURN id(n) AS i, n.name AS name")
        first = min(rows, key=lambda r: r["i"])
        most = first["i"] + 1
        assert await write("MATCH (n:Stay) WHERE id(n) < $p DELETE n", p=most) == 1
        assert set(self._names(reads, "stays")) == {5, 6, 7} - {first["name"]}

    async def test_the_id_of_anything_else_is_refused(self, write):
        from provisa.cypher.write_translator import CypherWriteParseError

        for asked in ("id(n.vet_id) = 1", "id(m) = 1"):
            with pytest.raises(CypherWriteParseError):
                await write(f"MATCH (n:Pet) WHERE {asked} DELETE n")

    @staticmethod
    def _vets(reads) -> dict:  # noqa: F811
        return dict(reads.execute("SELECT name, vet_id FROM pg.public.pets").fetchall())

    @pytest.mark.parametrize(
        ("test", "names", "set_on"),
        [
            # An item named as a column, or as the matched node, is the item, never the column.
            ("any(name IN $names WHERE name = n.name)", ["rex", "kit"], {"rex", "kit"}),
            ("any(n IN $names WHERE n = 'tom') AND n.species = 'cat'", ["tom"], {"tom", "kit"}),
            ("none(x IN $names WHERE x = n.name)", ["rex", "kit"], {"fido", "tom"}),
            ("single(x IN $names WHERE x = n.name)", ["rex", "rex", "tom"], {"tom"}),
            ("all(x IN $names WHERE x <> n.name)", ["rex"], {"fido", "tom", "kit"}),
            ("n.name IN [x IN $names | toLower(x)]", ["REX", "Tom"], {"rex", "tom"}),
            ("size([x IN $names WHERE x = n.name]) = 1", ["fido", "x"], {"fido"}),
            ("reduce(s = 0, x IN $names | s + x) = n.vet_id", [5, 6], {"tom", "kit"}),
        ],
    )
    async def test_a_list_in_the_where_of_a_set(self, write, reads, test, names, set_on):  # noqa: F811
        before = self._vets(reads)
        assert await write(f"MATCH (n:Pet) WHERE {test} SET n.vet_id = 12", names=names) == len(
            set_on
        )
        assert self._vets(reads) == {k: 12 if k in set_on else v for k, v in before.items()}

    async def test_a_list_in_the_where_of_a_delete(self, write, state, reads):  # noqa: F811
        rex = await _id(state, "Pet|1")
        assert (
            await write("MATCH (n:Pet) WHERE any(x IN $ids WHERE x = id(n)) DELETE n", ids=[rex])
            == 1
        )
        assert (
            await write(
                "MATCH (n:Pet) WHERE any(species IN $s WHERE species = n.species) DELETE n",
                s=["cat"],
            )
            == 2
        )
        assert self._names(reads) == ["fido"]

    @staticmethod
    def _likes(cypher, reads) -> None:  # noqa: F811
        """LIKES: a relationship from Pet to Vet a junction backs, in both roles' graphs."""
        from provisa.gql.label_map import JunctionMapping, RelationshipMapping

        reads.execute("CREATE TABLE pg.public.likes (pet_id INTEGER, vet_id INTEGER)")
        likes = RelationshipMapping(
            rel_type="LIKES",
            source_label="Pet",
            target_label="Vet",
            join_source_column="id",
            join_target_column="id",
            field_name="likes",
            via=JunctionMapping(
                catalog_name="pg",
                schema_name="public",
                table_name="likes",
                type_name="likes",
                source_columns=("pet_id",),
                target_columns=("vet_id",),
                source_types=(("integer", "integer"),),
                target_types=(("integer", "integer"),),
            ),
        )
        for graph in cypher.graphs.values():
            graph.relationships["LIKES"] = likes

    @staticmethod
    def _liked(reads) -> set:  # noqa: F811
        return set(reads.execute("SELECT pet_id, vet_id FROM pg.public.likes").fetchall())

    async def test_a_relationship_create_takes_the_where_of_its_match(
        self,
        write,
        state,  # noqa: F811
        cypher,  # noqa: F811
        reads,  # noqa: F811
    ):
        self._likes(cypher, reads)
        tom, bo = await _id(state, "Pet|3"), await _id(state, "Vet|11")
        query = (
            "MATCH (a:Pet), (b:Vet) WHERE id(a) = $a AND elementId(b) = toString($b) "
            "CREATE (a)-[:LIKES]->(b)"
        )
        assert await write(query, a=tom, b=bo) == 1
        assert self._liked(reads) == {(3, 11)}
        query = (
            "MATCH (a:Pet), (b:Vet) WHERE a.vet_id = b.id AND any(x IN $names WHERE x = a.name) "
            "CREATE (a)-[:LIKES]->(b)"
        )
        assert await write(query, names=["rex", "kit"]) == 2
        assert self._liked(reads) == {(3, 11), (1, 10), (4, 11)}
        # No node matched: nothing is written.
        assert await write("MATCH (a:Pet), (b:Vet) WHERE id(a) = -1 CREATE (a)-[:LIKES]->(b)") == 0

    async def test_a_relationship_is_created_only_from_the_rows_the_role_reads(
        self,
        write,
        cypher,  # noqa: F811
        reads,  # noqa: F811
    ):
        self._likes(cypher, reads)
        query = (
            "MATCH (a:Pet), (b:Vet) WHERE a.name IN ['rex', 'tom'] AND b.name = 'ada' "
            "CREATE (a)-[:LIKES]->(b)"
        )
        assert await write(query, role="dog_reader") == 1  # tom is no row dog_reader reads
        assert self._liked(reads) == {(1, 10)}


async def test_distinct_nodes_of_a_compound_key_are_each_counted(ask):
    (row,) = await ask("MATCH (n:Stay) RETURN count(DISTINCT n) AS c, count(n) AS every")
    assert row == {"c": 3, "every": 3}


async def test_independent_call_blocks_answer_a_node_by_its_number(ask, cypher, state, monkeypatch):  # noqa: F811
    import json
    from types import SimpleNamespace
    from typing import Any, cast

    from provisa.api.rest import cypher_router
    from provisa.gql.assembler import NumberTexts, assemble_rows, to_serializable
    from provisa.gql.translator_types import GraphVarKind
    from provisa.graph_analytics.node_numbers import MARK

    rex = await _id(state, "Pet|1")
    node = {"id": "Pet|1", "label": "Pet", "tableLabel": "Pet", "properties": {"name": "rex"}}
    rows = [{"n": json.dumps(node), "i": f"{MARK}Pet|1"}]

    async def block(*_args):
        return rows, {"n": GraphVarKind.NODE}, NumberTexts(), frozenset({"i"})

    monkeypatch.setattr(cypher_router, "_call_block", block)
    answer = await cypher_router._execute_multi_call(
        [SimpleNamespace(body=None)],
        cypher.graphs["analyst"],
        cypher_router.CypherRequest(query="a call"),
        cast(Any, state),
        "analyst",
        SimpleNamespace(context=SimpleNamespace(number_columns=frozenset())),
        assemble_rows,
        to_serializable,
        cast(Any, SimpleNamespace()),
        None,
    )
    assert answer.status_code == 200, answer.body
    (row,) = json.loads(bytes(answer.body))["rows"]
    assert (row["n"]["id"], row["i"]) == (rex, rex)


class TestReadInBatches:
    """REQ-1204: a result sent as it is read is numbered batch by batch."""

    async def test_each_batch_has_the_numbers_the_whole_result_has(self, state):  # noqa: F811
        rows = [
            {"i": f"{node_numbers.MARK}Batch|{n % 5}", "l": [f"{node_numbers.MARK}Batch|{n % 3}"]}
            for n in range(12)
        ]
        columns = frozenset({"i", "l"})
        split = []
        for at in range(0, len(rows), 5):
            split += await node_numbers.numbered(rows[at : at + 5], columns, state)
        assert split == await node_numbers.numbered(rows, columns, state)
        assert len({r["i"] for r in split}) == 5

    async def test_the_columns_that_are_one_nodes_number_are_told_from_the_rest(self):
        import sqlglot.expressions as exp

        def number() -> exp.Expr:
            return exp.Anonymous(this=NODE_NUMBER, expressions=[exp.column("k")])

        items = {
            "i": number(),
            "e": exp.cast(number(), "VARCHAR"),
            "l": exp.ArrayAgg(this=number()),
        }
        tree = exp.select(*(node_numbers._mark(v).as_(n) for n, v in items.items())).from_("t")
        columns = frozenset(items)
        assert node_numbers.whole_numbers(tree, columns) == {"i"}
        assert node_numbers.whole_numbers(tree, frozenset({"e", "l"})) == frozenset()
