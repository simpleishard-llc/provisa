# Copyright (c) 2026 Kenneth Stott
# Canary: fd9e0251-789b-43e2-90c8-720395628f97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: the Graph Data Science catalog and algorithms, called over Cypher.

Each call is a Cypher ``CALL gds.…`` read by the one command-call reader and run through the one
command invocation as the caller, in the caller's graph session. The projection's queries go
through the Cypher compiler and run on an in-memory DuckDB here: pets 1-4 (3 and 4 cats), vets
10 and 11, and TREATED_BY pet 1 -> 10, 2 -> 10, 3 -> 11, 4 -> 11 and 1 -> 11. ``analyst`` reads
every pet; ``dog_reader`` reads only the dogs, as a row rule would serve them.
"""

# Requirements: REQ-2448

from __future__ import annotations

import sys
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import duckdb
import networkx as nx
import pytest
import sqlglot.expressions as exp
from sqlalchemy import select

from provisa.api import graph_session
from provisa.api.errors import ApiError
from provisa.compiler import temp_tables
from provisa.compiler.temp_tables import TempSession
from provisa.core.schema_org import node_ids
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from tests.helpers import RendersTrees
from tests.unit.gds_graphs import nodes_of

pytestmark = pytest.mark.asyncio(loop_scope="session")

_ROLES = ("analyst", "dog_reader")


def _node(label: str, table: str, table_id: int, columns: list[str]) -> NodeMapping:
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
        properties={c: c for c in ["id", *columns]},
        physical_properties={c: c for c in ["id", *columns]},
    )


def _graph(pets_table: str) -> CypherLabelMap:
    return CypherLabelMap(
        nodes={
            "Pet": _node("Pet", pets_table, 1, ["name", "species", "vet_id"]),
            "Vet": _node("Vet", "vets", 2, ["name"]),
        },
        relationships={
            "TREATED_BY": RelationshipMapping(
                rel_type="TREATED_BY",
                source_label="Pet",
                target_label="Vet",
                join_source_column="vet_id",
                join_target_column="id",
                field_name="treated_by",
            ),
            "SEES": RelationshipMapping(
                rel_type="SEES",
                source_label="Pet",
                target_label="Vet",
                join_source_column="second_vet_id",
                join_target_column="id",
                field_name="sees",
            ),
        },
    )


@pytest.fixture
def reads():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    con.execute(
        "CREATE TABLE pg.public.pets (id INTEGER, name VARCHAR, species VARCHAR, "
        "vet_id INTEGER, second_vet_id INTEGER)"
    )
    con.execute("CREATE TABLE pg.public.vets (id INTEGER, name VARCHAR)")
    con.execute(
        "INSERT INTO pg.public.pets VALUES (1, 'rex', 'dog', 10, 11), (2, 'fido', 'dog', 10, NULL),"
        " (3, 'tom', 'cat', 11, NULL), (4, 'kit', 'cat', 11, NULL)"
    )
    con.execute("INSERT INTO pg.public.vets VALUES (10, 'ada'), (11, 'bo')")
    con.execute("CREATE TABLE pg.public.stays (pet INTEGER, day INTEGER, name INTEGER)")
    con.execute("INSERT INTO pg.public.stays VALUES (1, 1, 5), (1, 2, 6), (2, 1, 7)")
    # The rows a dog-only row rule serves dog_reader.
    con.execute("CREATE VIEW pg.public.dogs AS SELECT * FROM pg.public.pets WHERE species = 'dog'")
    return con


@pytest.fixture
def cypher(monkeypatch, reads, state):
    """Every Cypher read: the caller's graph, compiled and run on the DuckDB, its nodes registered
    as the surfaces register them; what was sent."""
    from provisa.api.data.cypher_commands import calls_commands, expand_functions, put_command_rows
    from provisa.bolt import session
    from provisa.compiler.given_rows import Bound
    from provisa.cypher.parser import parse_cypher
    from provisa.ephemeral import seam
    from provisa.gql.assembler import (
        assemble_rows,
        take_overrun,
        to_serializable,
    )
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql
    from provisa.graph_analytics import node_numbers
    from provisa.graph_analytics.columnar import _Gathering
    from provisa.transpiler.transpile import transpile_to_duckdb

    graphs = {"analyst": _graph("pets"), "dog_reader": _graph("dogs")}
    sent: list[tuple[str, str]] = []
    answered: list[str] = []
    internal: list[str] = []

    async def rows(tree, values, role, _state):
        sql = tree.sql(dialect="postgres")
        internal.append(sql)
        return reads.execute(transpile_to_duckdb(sql, generated=False), values).fetchall()

    def label_map(_ctx, role, include_ops, _state):
        assert include_ops
        return graphs[role]

    async def execute(query, params, role, roles=None, columnar=None):
        assert roles == [role]
        sent.append((query, role))
        graph = graphs[role]
        sql_ast, ordered, graph_vars = cypher_to_sql(parse_cypher(query, graph), graph, params)
        sql_ast = apply_graph_rewrites(expand_functions(sql_ast, role, state), graph_vars, graph)
        bound = Bound(list(ordered), params)
        if calls_commands(sql_ast):
            sql_ast = await put_command_rows(sql_ast, role, state, bound=bound)
        params = {**params, **bound.rows}
        put = await node_numbers.put(sql_ast, state, role, graph, bound.order, params)
        sql_ast, ordered = put.tree, put.ordered_params
        # DuckDB takes a list parameter as IN's right side; PostgreSQL has no such form.
        listed = [
            i for i in sql_ast.find_all(exp.In) if isinstance(i.args.get("field"), exp.Parameter)
        ]
        assert not listed, f"no PostgreSQL statement: {listed[0].sql()}"
        sql = sql_ast.sql(dialect="postgres")
        answered.append(sql)
        cur = reads.execute(transpile_to_duckdb(sql, generated=False), [params[n] for n in ordered])
        names = [d[0] for d in cur.description]
        if columnar is not None and not graph_vars:  # as columnar.answered answers one
            gathered = _Gathering(names)
            gathered.rows(cur.fetchall())
            found = await gathered.finished(state, put.columns, columnar)
            return found.names, found, None
        raw = take_overrun([dict(zip(names, r)) for r in cur.fetchall()])
        rows = [to_serializable(r, keep_values=True) for r in assemble_rows(raw, graph_vars)]
        rows = await seam.identified(rows, state, temp_tables.current(), None)
        rows = await node_numbers.numbered(rows, put.columns, state)
        columns = list(raw[0]) if raw else names
        return columns, [[r[c] for c in columns] for r in rows], None

    monkeypatch.setattr(session, "_bolt_label_map", label_map)
    monkeypatch.setattr(session, "_execute_cypher", execute)
    monkeypatch.setattr(node_numbers, "rows", rows)
    # ``sql``: each statement run; ``internal``: each read made to number the nodes of one.
    return SimpleNamespace(
        sent=sent, execute=execute, sql=answered, internal=internal, graphs=graphs
    )


class _Engine(RendersTrees):
    """The federation engine a command's declared columns are governed on: DuckDB in process."""

    dialect = "duckdb"

    def address_replicas(self, sql):
        return sql

    def physical_tree(self, pg, *, generated: bool):
        from provisa.transpiler.transpile import duckdb_lowered

        return duckdb_lowered(pg, generated=generated)

    async def execute_engine(self, statement, params=None, **_):
        cur = duckdb.connect().execute(statement.text, list(statement.values))
        return SimpleNamespace(
            column_names=[d[0] for d in cur.description],
            column_types=[str(d[1]) for d in cur.description],
            rows=cur.fetchall(),
        )


@pytest.fixture(params=["written", "bound"])
def state(control_plane, monkeypatch, request):
    """``written``: a command's rows are literals of the statement, as few are; ``bound``: they
    are one value it binds, as many are (compiler.given_rows). Each test holds of both."""
    from provisa.compiler import given_rows
    from provisa.core.builtin_commands import declared

    if request.param == "bound":
        monkeypatch.setattr(given_rows, "LITERAL_ROWS", 0)

    functions = {}
    for fn in declared():
        if fn["name"].startswith("gds_"):
            fn["visible_to"] = list(_ROLES)  # as the build widens viewer's grant
            functions[fn["name"]] = fn
    role = {"capabilities": ["catalog_read"], "domain_access": ["meta"]}
    return SimpleNamespace(
        tracked_functions=functions,
        tracked_webhooks={},
        undefined_commands={},
        ruled_columns={},
        meta_roles={},
        role_chains={},
        rls_contexts={},
        contexts={r: SimpleNamespace() for r in _ROLES},
        roles={r: {"id": r, **role} for r in _ROLES},
        federation_engine=_Engine(),
        model_db=control_plane.org(holds="model"),
        tenant_db=control_plane.org(holds="state"),
    )


@pytest.fixture
def session_of():
    """A principal's graph session, bound for one statement that holds its row."""

    @contextmanager
    def bound(user_id: str = "ann"):
        held = graph_session.GraphSession(
            user_id, TempSession(id=graph_session.session_id(user_id)), False, locked=True
        )
        token = graph_session._bound.set(held)  # pyright: ignore[reportPrivateUsage]
        temp = temp_tables.bind(held.session)
        try:
            yield held
        finally:
            temp_tables.unbind(temp)
            graph_session._bound.reset(token)  # pyright: ignore[reportPrivateUsage]

    return bound


async def _known(state) -> dict[int, str]:
    """Each registered node id to its graph identity (``Pet|1``)."""
    async with state.model_db.acquire() as conn:
        held = await conn.execute_core(select(node_ids.c.id, node_ids.c.composite_id))
        return {r.id: r.composite_id for r in held.fetchall()}


async def _call(state, role: str, query: str, params: dict | None = None) -> list[dict]:
    from provisa.api.data.action_exec import run_cypher_call
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call(query, params or {})
    assert call is not None, query
    _cols, rows = await run_cypher_call(call, state, role)
    return rows


_NODES = "MATCH (p:Pet) RETURN id(p) AS id"
_RELS = "MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) RETURN id(p) AS source, id(v) AS target"


def _pets_and_vets() -> nx.MultiDiGraph:
    """The analyst's graph of pets and vets over TREATED_BY, as gds.graph.project holds it."""
    g = nx.MultiDiGraph()
    g.add_nodes_from(["Pet|1", "Pet|2", "Pet|3", "Pet|4", "Vet|10", "Vet|11"])
    g.add_edges_from(
        [("Pet|1", "Vet|10"), ("Pet|2", "Vet|10"), ("Pet|3", "Vet|11"), ("Pet|4", "Vet|11")]
    )
    return g


class TestProjection:
    async def test_project_answers_its_counts(self, state, cypher, session_of):
        with session_of():
            (row,) = await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
        assert row["graphName"] == "g"
        assert (row["nodeCount"], row["relationshipCount"]) == (6, 4)
        assert set(row["nodeProjection"]) == {"Pet", "Vet"}
        assert set(row["relationshipProjection"]) == {"TREATED_BY"}

    async def test_its_reads_are_the_callers_cypher(self, state, cypher, session_of):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
        assert cypher.sent == [("MATCH (n:Pet) RETURN id(n) AS id", "analyst")]

    async def test_a_projection_holds_only_the_rows_the_role_reads(self, state, cypher, session_of):
        with session_of("ann"):
            await _call(state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], '*')")
            every = await _call(state, "analyst", "CALL gds.pageRank.stream('g')")
        with session_of("dee"):
            await _call(state, "dog_reader", "CALL gds.graph.project('g', ['Pet', 'Vet'], '*')")
            dogs = await _call(state, "dog_reader", "CALL gds.pageRank.stream('g')")
        known = await _known(state)
        assert {known[r["nodeId"]] for r in every} == {
            "Pet|1",
            "Pet|2",
            "Pet|3",
            "Pet|4",
            "Vet|10",
            "Vet|11",
        }
        assert {known[r["nodeId"]] for r in dogs} == {"Pet|1", "Pet|2", "Vet|10", "Vet|11"}

    async def test_a_cypher_projection_holds_only_the_rows_the_role_reads(
        self, state, cypher, session_of
    ):
        with session_of("dee"):
            (row,) = await _call(
                state,
                "dog_reader",
                "CALL gds.graph.project.cypher('g', $nodes, $rels, {validateRelationships: false})",
                {"nodes": _NODES, "rels": _RELS},
            )
        # Only the dogs; and each relationship it reads ends at a vet the node query left out.
        assert (row["nodeCount"], row["relationshipCount"]) == (2, 0)
        assert cypher.sent == [(_NODES, "dog_reader"), (_RELS, "dog_reader")]

    async def test_a_cypher_relationship_to_an_unprojected_node_is_refused_by_default(
        self, state, cypher, session_of
    ):
        with session_of(), pytest.raises(ApiError) as caught:
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project.cypher('g', $nodes, $rels)",
                {"nodes": _NODES, "rels": _RELS},
            )
        assert caught.value.code == "gds.relationship_end_not_projected"

    async def test_validate_relationships_false_leaves_it_out(self, state, cypher, session_of):
        with session_of():
            (row,) = await _call(
                state,
                "analyst",
                "CALL gds.graph.project.cypher('g', $nodes, $rels, {validateRelationships: false})",
                {"nodes": _NODES, "rels": _RELS},
            )
        assert (row["nodeCount"], row["relationshipCount"]) == (4, 0)

    async def test_an_unknown_label_is_refused_by_name(self, state, cypher, session_of):
        with session_of(), pytest.raises(ApiError) as caught:
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Owner', '*')")
        assert caught.value.code == "gds.unknown_label"
        assert cypher.sent == []

    async def test_a_name_held_is_refused(self, state, cypher, session_of):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
            with pytest.raises(ApiError) as caught:
                await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
        assert caught.value.code == "gds.graph_exists"

    async def test_list_and_drop(self, state, cypher, session_of):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], '*')")
            (listed,) = await _call(state, "analyst", "CALL gds.graph.list()")
            (dropped,) = await _call(state, "analyst", "CALL gds.graph.drop('g')")
            after = await _call(state, "analyst", "CALL gds.graph.list()")
            with pytest.raises(ApiError) as caught:
                await _call(state, "analyst", "CALL gds.graph.drop('g')")
            quiet = await _call(state, "analyst", "CALL gds.graph.drop('g', false)")
        assert listed["graphName"] == dropped["graphName"] == "g"
        assert (listed["nodeCount"], listed["relationshipCount"]) == (6, 5)
        assert after == [] and quiet == []
        assert caught.value.code == "gds.graph_not_found"

    async def test_a_projection_is_its_principals_alone(self, state, cypher, session_of):
        with session_of("ann"):
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
        with session_of("bob"):
            assert await _call(state, "analyst", "CALL gds.graph.list()") == []

    async def test_with_no_graph_session_bound_it_is_refused(self, state, cypher):
        with pytest.raises(ApiError) as caught:
            await _call(state, "analyst", "CALL gds.graph.list()")
        assert caught.value.code == "gds.no_graph_session"


class TestWildcards:
    async def test_the_wildcard_keeps_no_label_or_type(self, state, cypher, session_of):
        from provisa.graph_analytics import catalog

        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', '*', '*')")
            held = await catalog.get(state, "g")
        assert {of["labels"] for of in nodes_of(held.graph).values()} == {("__ALL__",)}
        assert set(held.orientations) == {"__ALL__"}
        assert held.graph.relationship_count == 5


class TestPageRank:
    async def test_a_run_cut_short_says_it_did_not_converge(self, state, cypher, session_of):
        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            (row,) = await _call(
                state, "analyst", "CALL gds.pageRank.stats('g', {maxIterations: 1})"
            )
        assert (row["didConverge"], row["ranIterations"]) == (False, 1)

    async def test_stream_answers_neo4j_scores(self, state, cypher, session_of):
        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            rows = await _call(state, "analyst", "CALL gds.pageRank.stream('g')")
        known = await _known(state)
        # A pet has no relationship to it: 1 - d. A vet: 1 - d, and d of each of its two pets'.
        assert {known[r["nodeId"]]: round(r["score"], 9) for r in rows} == {
            **{f"Pet|{i}": 0.15 for i in range(1, 5)},
            "Vet|10": 0.405,
            "Vet|11": 0.405,
        }

    async def test_stats_answers_the_run(self, state, cypher, session_of):
        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            (row,) = await _call(
                state, "analyst", "CALL gds.pageRank.stats('g', {maxIterations: 100})"
            )
        assert row["didConverge"] is True and row["ranIterations"] >= 1
        assert set(row["centralityDistribution"]) == {
            "min",
            "max",
            "mean",
            "p50",
            "p75",
            "p90",
            "p95",
            "p99",
            "p999",
        }
        assert row["configuration"]["dampingFactor"] == 0.85

    async def test_mutate_sets_the_score_in_the_projection(self, state, cypher, session_of):
        from provisa.graph_analytics import catalog

        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            (row,) = await _call(
                state, "analyst", "CALL gds.pageRank.mutate('g', {mutateProperty: 'pr'})"
            )
            held = await catalog.get(state, "g")
            with pytest.raises(ApiError) as caught:
                await _call(
                    state, "analyst", "CALL gds.pageRank.mutate('g', {mutateProperty: 'pr'})"
                )
        assert row["nodePropertiesWritten"] == 6
        assert held.graph.node_count == 6
        assert all("pr" in of["properties"] for of in nodes_of(held.graph).values())
        assert caught.value.code == "gds.property_exists"

    async def test_an_unexpected_configuration_key_is_refused(self, state, cypher, session_of):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
            with pytest.raises(ApiError) as caught:
                await _call(state, "analyst", "CALL gds.pageRank.stream('g', {damping: 0.5})")
        assert caught.value.code == "gds.unexpected_configuration_key"


class TestWcc:
    async def test_stream_matches_networkx(self, state, cypher, session_of):
        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            rows = await _call(state, "analyst", "CALL gds.wcc.stream('g')")
        known = await _known(state)
        got: dict[int, set[str]] = {}
        for r in rows:
            got.setdefault(r["componentId"], set()).add(known[r["nodeId"]])
        expected = list(nx.weakly_connected_components(_pets_and_vets()))
        assert sorted(map(sorted, got.values())) == sorted(map(sorted, expected))

    async def test_stats_counts_the_components(self, state, cypher, session_of):
        with session_of():
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project('g', ['Pet', 'Vet'], ['TREATED_BY', 'SEES'])",
            )
            (every,) = await _call(state, "analyst", "CALL gds.wcc.stats('g')")
            (treated,) = await _call(
                state, "analyst", "CALL gds.wcc.stats('g', {relationshipTypes: ['TREATED_BY']})"
            )
        # SEES joins pet 1 to vet 11: one component; over TREATED_BY alone, two.
        assert (every["componentCount"], treated["componentCount"]) == (1, 2)
        assert treated["componentDistribution"]["max"] == 3

    async def test_mutate_sets_the_component_in_the_projection(self, state, cypher, session_of):
        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            (row,) = await _call(
                state, "analyst", "CALL gds.wcc.mutate('g', {mutateProperty: 'component'})"
            )
        assert (row["componentCount"], row["nodePropertiesWritten"]) == (2, 6)


class TestNodeIds:
    async def test_a_cypher_projections_id_of_a_node_is_the_nodes_id(
        self, state, cypher, session_of
    ):
        """The id every graph client is given, not the key ``id(n)`` reads, which two labels'
        nodes may share."""
        with session_of():
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project.cypher('g', $nodes, $rels)",
                {
                    "nodes": "MATCH (p:Pet) RETURN id(p) AS id UNION MATCH (v:Vet) "
                    "RETURN id(v) AS id",
                    "rels": "MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) "
                    "RETURN id(p) AS source, id(v) AS target, 'id(p) AS id' AS type",
                },
            )
            rows = await _call(state, "analyst", "CALL gds.pageRank.stream('g')")
            (listed,) = await _call(state, "analyst", "CALL gds.graph.list('g')")
        known = await _known(state)
        assert {known[r["nodeId"]]: round(r["score"], 9) for r in rows} == {
            **{f"Pet|{i}": 0.15 for i in range(1, 5)},
            "Vet|10": 0.405,
            "Vet|11": 0.405,
        }
        # The text of a string is left as it is.
        assert set(listed["schema"]["relationships"]) == {"id(p) AS id"}

    async def test_an_id_that_is_no_integer_is_refused(self, state, cypher, session_of):
        with session_of(), pytest.raises(ApiError) as caught:
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project.cypher('g', 'MATCH (p:Pet) RETURN p.name AS id', $rels)",
                {"rels": _RELS},
            )
        assert caught.value.code == "gds.node_id_not_an_integer"

    @pytest.mark.parametrize("answered", ["p.id", "p._id", "7", "id(p) + 1", "count(*)"])
    async def test_an_integer_that_is_not_a_nodes_id_is_refused(
        self, state, cypher, session_of, answered
    ):
        """A key may be another node's id: asNode would answer that one."""
        with session_of(), pytest.raises(ApiError) as caught:
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project.cypher('g', $nodes, $rels)",
                {"nodes": f"MATCH (p:Pet) RETURN {answered} AS id", "rels": _RELS},
            )
        assert caught.value.code == "gds.node_id_not_a_node_s"
        assert "id(n) AS id" in str(caught.value.detail)
        with session_of(), pytest.raises(ApiError) as caught:
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project.cypher('g', $nodes, $rels)",
                {
                    "nodes": _NODES,
                    "rels": f"MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) RETURN {answered} AS source, "
                    "id(v) AS target",
                },
            )
        assert "id(n) AS source" in str(caught.value.detail)

    @pytest.mark.parametrize(
        "nodes",
        [
            "MATCH (p:Pet) RETURN p AS id",
            "MATCH (p:Pet) RETURN elementId(p) AS id",
            "MATCH (p:Pet) WITH id(p) AS i, p.name AS name RETURN i AS id ORDER BY i",
            "MATCH (p:Pet) WHERE id(p) >= 0 RETURN id(p) AS id",
        ],
    )
    async def test_every_form_of_a_nodes_id_is_taken(self, state, cypher, session_of, nodes):
        from provisa.graph_analytics import catalog

        with session_of():
            await _call(
                state,
                "analyst",
                "CALL gds.graph.project.cypher('g', $nodes, $rels, {validateRelationships: false})",
                {"nodes": nodes, "rels": _RELS},
            )
            held = await catalog.get(state, "g")
        known = await _known(state)
        assert {known[n] for n in nodes_of(held.graph)} == {f"Pet|{i}" for i in range(1, 5)}


class TestMaps:
    async def test_a_map_column_is_a_map_in_a_call_alone(self, state, cypher, session_of):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
            (row,) = await _call(
                state,
                "analyst",
                "CALL gds.wcc.stats('g') YIELD componentDistribution, configuration",
            )
            (listed,) = await _call(state, "analyst", "CALL gds.graph.list()")
        assert row["componentDistribution"]["max"] == 1
        assert row["configuration"]["nodeLabels"] == ["*"]
        assert listed["schema"]["nodes"] == {"Pet": {}}

    async def test_a_map_column_and_its_keys_in_a_statement(self, state, cypher, session_of):
        """As Neo4j's documentation reads one: centralityDistribution.max."""
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
            columns, rows, _ = await cypher.execute(
                "CALL gds.pageRank.stats('g') YIELD centralityDistribution AS c "
                "RETURN c.max AS max, c",
                {},
                "analyst",
                roles=["analyst"],
            )
        assert columns == ["max", "c"]
        assert rows[0][0] == pytest.approx(0.15)
        assert rows[0][1]["max"] == pytest.approx(0.15)

    @pytest.mark.parametrize(
        ("asked", "answer"),
        [
            ("c.max + 1", 1.15),
            ("1 - c.max", 0.85),
            ("-c.max", -0.15),
            ("(c.max + 1) * 2 - c.max", 2.15),
            ("c.max * 100 % 4", 3.0),
            ("c.max / 2", 0.075),
            ("c.max ^ 2", 0.0225),
            ("c.nothing + 1", None),
        ],
    )
    async def test_arithmetic_on_a_key(self, state, cypher, session_of, asked, answer):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
            _, ((value, kept, over),), _ = await cypher.execute(
                "CALL gds.pageRank.stats('g') YIELD centralityDistribution AS c "
                f"WITH c, {asked} AS kept RETURN {asked} AS y, kept, kept > 1",
                {},
                "analyst",
                roles=["analyst"],
            )
        assert value == (None if answer is None else pytest.approx(answer, abs=1e-4)) == kept
        assert over == (None if answer is None else answer > 1)

    async def test_of_integers_it_is_an_integer_and_of_a_string_a_string(
        self, state, cypher, session_of
    ):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
            _, ((more, half, rest, joined),), _ = await cypher.execute(
                "CALL gds.wcc.stats('g', {concurrency: 4, jobId: 'job'}) YIELD configuration AS f "
                "RETURN f.concurrency + 1, (f.concurrency + 1) / 2, (f.concurrency + 1) % 2, "
                "f.jobId + 1",
                {},
                "analyst",
                roles=["analyst"],
            )
            assert [(type(v), v) for v in (more, half, rest)] == [(int, 5), (int, 2), (int, 1)]
            assert joined == "job1"
            with pytest.raises(Exception, match="takes numbers"):
                await cypher.execute(
                    "CALL gds.wcc.stats('g') YIELD configuration AS f RETURN f.nodeLabels * 2",
                    {},
                    "analyst",
                    roles=["analyst"],
                )


class TestAsNode:
    @pytest.fixture
    def run(self, state, cypher, session_of):
        """A statement run as ``role`` once the analyst has projected the pets and vets."""

        async def answer(query: str, role: str = "analyst", **params):
            from provisa.graph_analytics import catalog

            with session_of():
                if not await catalog.names(state):
                    await _call(
                        state,
                        "analyst",
                        "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')",
                    )
                _, rows, _ = await cypher.execute(query, params, role, roles=[role])
            return rows

        return answer

    async def _id(self, run, state, identity: str) -> int:
        await run("RETURN 1 AS one")
        return next(i for i, known in (await _known(state)).items() if known == identity)

    async def test_the_documented_statement(self, run):
        rows = await run(
            "CALL gds.pageRank.stream('g') YIELD nodeId, score "
            "RETURN gds.util.asNode(nodeId).name AS name, score ORDER BY score DESC, name ASC"
        )
        assert [r[0] for r in rows] == ["ada", "bo", "fido", "kit", "rex", "tom"]

    async def test_the_node_itself(self, run, state):
        rows = await run(
            "CALL gds.pageRank.stream('g') YIELD nodeId, score "
            "RETURN nodeId, gds.util.asNode(nodeId) AS n"
        )
        known = await _known(state)
        assert len(rows) == 6
        for node_id, node in rows:
            assert node["id"] == node_id
            assert f"{node['label']}|{node['properties']['id']}" == known[node_id]

    async def test_it_is_the_node_a_match_answers(self, run):
        (found,) = await run(
            "CALL gds.pageRank.stream('g') YIELD nodeId WITH gds.util.asNode(nodeId) AS n "
            "WHERE n.name = 'rex' RETURN n"
        )
        assert found == (await run("MATCH (p:Pet) WHERE p.name = 'rex' RETURN p"))[0]

    async def test_no_node_is_lost_to_the_roles_row_cap(self, run, state, cypher):
        """A role is answered at most its cap of rows a read, so its nodes are read by as many."""
        state.roles["analyst"]["max_rows"] = 6
        await run("RETURN 1 AS one")
        state.roles["analyst"]["max_rows"] = 2
        ids = [i for i, known in (await _known(state)).items() if known.startswith("Pet|")]
        cypher.sent.clear()
        rows = await run("UNWIND $ids AS i RETURN gds.util.asNode(i).name AS name", ids=ids)
        assert sorted(r[0] for r in rows) == ["fido", "kit", "rex", "tom"]
        assert len([q for q, _ in cypher.sent if q.startswith("MATCH")]) == 2

    async def test_a_ranking_reads_every_row_the_cap_holds_back(self, run, state):
        """REQ-005: the role's cap bounds the statement's answer after it ranks the rows, not
        the rows it ranks (the statement's own governance caps its answer)."""
        await run("RETURN 1 AS one")
        state.roles["analyst"]["max_rows"] = 2
        rows = await run(
            "CALL gds.pageRank.stream('g') YIELD nodeId, score "
            "RETURN gds.util.asNode(nodeId).name AS name ORDER BY score DESC, name LIMIT 2"
        )
        assert rows == [["ada"], ["bo"]]

    async def test_a_count_of_a_commands_rows_stays_within_the_cap(self, run, state):
        """REQ-005: no form of statement counts past the cap the command's rows are read under."""
        await run("RETURN 1 AS one")
        state.roles["analyst"]["max_rows"] = 2
        for query in (
            "CALL gds.pageRank.stream('g') YIELD nodeId RETURN count(*) AS n",
            "CALL gds.pageRank.stream('g') YIELD nodeId WITH count(nodeId) AS n RETURN n",
            "CALL gds.pageRank.stream('g') YIELD nodeId RETURN size(collect(nodeId)) AS n",
        ):
            assert await run(query) == [[2]], query

    async def test_a_property_a_node_has_not_is_null(self, run):
        rows = await run(
            "CALL gds.pageRank.stream('g') YIELD nodeId "
            "WITH gds.util.asNode(nodeId) AS n RETURN n.name AS name, n.species AS s ORDER BY name"
        )
        assert [tuple(r) for r in rows][:3] == [("ada", None), ("bo", None), ("fido", "dog")]

    async def test_in_an_aggregate_and_after_a_cut(self, run):
        rows = await run(
            "CALL gds.wcc.stream('g') YIELD nodeId, componentId "
            "RETURN componentId, collect(gds.util.asNode(nodeId).name) AS names"
        )
        assert sorted(sorted(r[1]) for r in rows) == [["ada", "fido", "rex"], ["bo", "kit", "tom"]]
        rows = await run(
            "CALL gds.pageRank.stream('g') YIELD nodeId, score "
            "WITH nodeId, score ORDER BY score DESC LIMIT 2 "
            "RETURN gds.util.asNode(nodeId).name AS name ORDER BY name"
        )
        assert rows == [["ada"], ["bo"]]

    async def test_a_number_a_parameter_and_an_unknown_id(self, run, state):
        rex = await self._id(run, state, "Pet|1")
        assert await run(f"RETURN gds.util.asNode({rex}).name AS name") == [["rex"]]
        assert await run("RETURN gds.util.asNode($id).name AS name", id=rex) == [["rex"]]
        assert await run("RETURN gds.util.asNode(987654) AS n") == [[None]]

    async def test_a_node_the_role_may_not_read_is_null(self, run, state):
        tom = await self._id(run, state, "Pet|3")
        assert await run("RETURN gds.util.asNode($id) AS n", role="dog_reader", id=tom) == [[None]]

    async def test_the_nodes_a_list_of_ids_is(self, run, state):
        """gds.util.asNodes: those that are nodes, in the list's order, however often each."""
        rex, bo = await self._id(run, state, "Pet|1"), await self._id(run, state, "Vet|11")
        for asked in ("$ids", f"[{bo}, 987654, {rex}, {bo}]"):
            ((nodes, names, size, first, none),) = await run(
                f"RETURN gds.util.asNodes({asked}) AS nodes, "
                f"[n IN gds.util.asNodes({asked}) | n.name] AS names, "
                f"size(gds.util.asNodes({asked})), gds.util.asNodes({asked})[0].name, "
                "gds.util.asNodes([987654])",
                ids=[bo, 987654, rex, bo],
            )
            assert [n["id"] for n in nodes] == [bo, rex, bo]
            assert nodes[1] == (await run("MATCH (p:Pet) WHERE p.name = 'rex' RETURN p"))[0][0]
            assert (names, size, first, none) == (["bo", "rex", "bo"], 3, "bo", [])

    async def test_the_nodes_of_the_ids_a_statement_collects(self, run):
        for asked in (
            "RETURN gds.util.asNodes(collect(nodeId)) AS nodes",
            "WITH collect(nodeId) AS ids RETURN gds.util.asNodes(ids) AS nodes",
            "WITH gds.util.asNodes(collect(DISTINCT nodeId)) AS held RETURN held AS nodes",
        ):
            ((nodes,),) = await run(f"CALL gds.pageRank.stream('g') YIELD nodeId {asked}")
            names = sorted(n["properties"]["name"] for n in nodes)
            assert names == ["ada", "bo", "fido", "kit", "rex", "tom"], asked

    async def test_nodes_the_role_may_not_read_are_left_out(self, run, state):
        rex, tom = await self._id(run, state, "Pet|1"), await self._id(run, state, "Pet|3")
        ((names,),) = await run(
            "RETURN [n IN gds.util.asNodes($ids) | n.name]", role="dog_reader", ids=[tom, rex]
        )
        assert names == ["rex"]

    async def test_a_matched_nodes_own_id_is_that_node(self, run, cypher):
        rows = await run(
            "MATCH (p:Pet) RETURN gds.util.asNode(id(p)) AS n, gds.util.asNode(id(p)).name, p"
        )
        assert len(rows) == 4 and all(
            n == p and name == p["properties"]["name"] for n, name, p in rows
        )
        ((nodes,),) = await run("MATCH (p:Pet) RETURN gds.util.asNodes(collect(id(p))) AS nodes")
        assert sorted(n["properties"]["name"] for n in nodes) == ["fido", "kit", "rex", "tom"]

    async def test_a_value_that_is_no_node_id_is_refused(self, run):
        with pytest.raises(ApiError) as caught:
            await run("MATCH (p:Pet) RETURN gds.util.asNode(p.id) AS n")
        assert caught.value.code == "cypher.function_call_refused"


class TestCompoundKeys:
    @pytest.fixture(autouse=True)
    def _with_stays(self, monkeypatch):
        """The graph with a label whose key is two columns, and whose name is a number."""
        plain = _graph

        def graph(pets_table: str) -> CypherLabelMap:
            held = plain(pets_table)
            stay = replace(
                _node("Stay", "stays", 3, ["pet", "day", "name"]),
                id_column="pet",
                pk_columns=["pet", "day"],
                key_columns=("pet", "day"),
                properties={c: c for c in ("pet", "day", "name")},
            )
            return CypherLabelMap(
                nodes={**held.nodes, "Stay": stay}, relationships=held.relationships
            )

        monkeypatch.setattr(sys.modules[__name__], "_graph", graph)

    async def test_each_row_of_a_compound_key_is_a_node_and_is_found_by_its_id(
        self, state, cypher, session_of
    ):
        with session_of():
            (made,) = await _call(state, "analyst", "CALL gds.graph.project('g', 'Stay', '*')")
            _, rows, _ = await cypher.execute(
                "CALL gds.pageRank.stream('g') YIELD nodeId "
                "RETURN nodeId, gds.util.asNode(nodeId) AS n, gds.util.asNode(nodeId).name AS name",
                {},
                "analyst",
                roles=["analyst"],
            )
        assert made["nodeCount"] == 3
        assert len({r[0] for r in rows}) == 3
        assert all(r[1]["id"] == r[0] for r in rows)
        assert {(r[1]["properties"]["pet"], r[1]["properties"]["day"]) for r in rows} == {
            (1, 1),
            (1, 2),
            (2, 1),
        }
        # A name is text on one label and a number on this one: the number is answered as one.
        assert sorted(r[2] for r in rows) == [5, 6, 7]

    async def test_a_property_of_no_one_type_is_its_value_after_a_with(
        self, state, cypher, session_of
    ):
        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', '*', '*')")
            _, rows, _ = await cypher.execute(
                "CALL gds.pageRank.stream('g') YIELD nodeId WITH gds.util.asNode(nodeId) AS n "
                "RETURN n.name AS name, n.name + 1 AS more, n.name > 5 AS over, n.day AS day",
                {},
                "analyst",
                roles=["analyst"],
            )
        found = {r[0]: tuple(r[1:]) for r in rows}
        assert found[5] == (6, False, 1) and found[6][:2] == (7, True)
        assert found["rex"] == ("rex1", None, None)
