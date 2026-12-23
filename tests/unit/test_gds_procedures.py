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

from contextlib import contextmanager
from types import SimpleNamespace

import duckdb
import networkx as nx
import pytest

from provisa.api import graph_session
from provisa.api.errors import ApiError
from provisa.compiler.temp_tables import TempSession
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from tests.helpers import RendersTrees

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
    # The rows a dog-only row rule serves dog_reader.
    con.execute("CREATE VIEW pg.public.dogs AS SELECT * FROM pg.public.pets WHERE species = 'dog'")
    return con


@pytest.fixture
def cypher(monkeypatch, reads):
    """Every Cypher read: the caller's graph, compiled and run on the DuckDB; what was sent."""
    from provisa.bolt import session
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.assembler import assemble_rows, take_overrun, to_serializable
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql
    from provisa.transpiler.transpile import transpile_to_duckdb

    graphs = {"analyst": _graph("pets"), "dog_reader": _graph("dogs")}
    sent: list[tuple[str, str]] = []

    def label_map(_ctx, role, include_ops, _state):
        assert include_ops
        return graphs[role]

    async def execute(query, params, role, roles=None):
        assert roles == [role]
        sent.append((query, role))
        graph = graphs[role]
        sql_ast, ordered, graph_vars = cypher_to_sql(parse_cypher(query, graph), graph, params)
        sql = apply_graph_rewrites(sql_ast, graph_vars, graph).sql(dialect="postgres")
        cur = reads.execute(transpile_to_duckdb(sql, generated=False), [params[n] for n in ordered])
        names = [d[0] for d in cur.description]
        raw = take_overrun([dict(zip(names, r)) for r in cur.fetchall()])
        rows = [to_serializable(r, keep_values=True) for r in assemble_rows(raw, graph_vars)]
        columns = list(raw[0]) if raw else names
        return columns, [[r[c] for c in columns] for r in rows], None

    monkeypatch.setattr(session, "_bolt_label_map", label_map)
    monkeypatch.setattr(session, "_execute_cypher", execute)
    return SimpleNamespace(sent=sent)


class _Engine(RendersTrees):
    """The federation engine a command's declared columns are governed on: DuckDB in process."""

    dialect = "duckdb"

    def address_replicas(self, sql):
        return sql

    async def execute_engine(self, statement, params=None, **_):
        cur = duckdb.connect().execute(self.ran(statement))
        return SimpleNamespace(
            column_names=[d[0] for d in cur.description],
            column_types=[str(d[1]) for d in cur.description],
            rows=cur.fetchall(),
        )


@pytest.fixture
def state():
    from provisa.core.builtin_commands import declared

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
        tenant_db=SimpleNamespace(search_path="org_1"),
    )


@contextmanager
def _in_session(user_id: str, generation: int):
    """The principal's graph session bound for one statement, at ``generation``."""
    held = graph_session.GraphSession(
        user_id, TempSession(id=graph_session.session_id(user_id), generation=generation), False
    )
    token = graph_session._bound.set(held)  # pyright: ignore[reportPrivateUsage]
    try:
        yield held
    finally:
        graph_session._bound.reset(token)  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def session_of():
    """A principal's graph session, begun as graph_session begins one; each statement bound in
    it."""
    began = {}

    @contextmanager
    def bound(user_id: str = "ann", generation: int | None = None):
        if generation is None:
            generation = began.setdefault(
                user_id,
                graph_session._first_generation(),  # pyright: ignore[reportPrivateUsage]
            )
        with _in_session(user_id, generation) as held:
            yield held

    return bound


async def _call(state, role: str, query: str, params: dict | None = None) -> list[dict]:
    from provisa.api.data.action_exec import run_cypher_call
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call(query, params or {})
    assert call is not None, query
    _cols, rows = await run_cypher_call(call, state, role)
    return rows


_NODES = "MATCH (p:Pet) RETURN p.id AS id"
_RELS = "MATCH (p:Pet)-[:TREATED_BY]->(v:Vet) RETURN p.id AS source, v.id AS target"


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
        assert cypher.sent == [("MATCH (n:Pet) RETURN n.id AS id", "analyst")]

    async def test_a_projection_holds_only_the_rows_the_role_reads(self, state, cypher, session_of):
        with session_of("ann"):
            await _call(state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], '*')")
            every = await _call(state, "analyst", "CALL gds.pageRank.stream('g')")
        with session_of("dee"):
            await _call(state, "dog_reader", "CALL gds.graph.project('g', ['Pet', 'Vet'], '*')")
            dogs = await _call(state, "dog_reader", "CALL gds.pageRank.stream('g')")
        assert {r["nodeId"] for r in every} == {
            "Pet|1",
            "Pet|2",
            "Pet|3",
            "Pet|4",
            "Vet|10",
            "Vet|11",
        }
        assert {r["nodeId"] for r in dogs} == {"Pet|1", "Pet|2", "Vet|10", "Vet|11"}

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

    async def test_a_projection_lasts_while_its_session_goes_on(self, state, cypher, session_of):
        with session_of("ann") as first:
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
        # Later statements of the same session, each write advancing its generation by one.
        with session_of("ann", first.session.generation + 3):
            (listed,) = await _call(state, "analyst", "CALL gds.graph.list()")
        assert listed["graphName"] == "g"

    async def test_a_projection_is_gone_after_the_session_clears(self, state, cypher, session_of):
        with session_of("ann"):
            await _call(state, "analyst", "CALL gds.graph.project('g', 'Pet', '*')")
        # Cleared: the principal's next statement begins a new session (graph_session.clear).
        next_session = graph_session._first_generation()  # pyright: ignore[reportPrivateUsage]
        with session_of("ann", next_session):
            assert await _call(state, "analyst", "CALL gds.graph.list()") == []
            with pytest.raises(ApiError):
                await _call(state, "analyst", "CALL gds.pageRank.stream('g')")

    async def test_with_no_graph_session_bound_it_is_refused(self, state, cypher):
        with pytest.raises(ApiError) as caught:
            await _call(state, "analyst", "CALL gds.graph.list()")
        assert caught.value.code == "gds.no_graph_session"


class TestWildcards:
    async def test_the_wildcard_keeps_no_label_or_type(self, state, cypher, session_of):
        from provisa.graph_analytics import catalog

        with session_of():
            await _call(state, "analyst", "CALL gds.graph.project('g', '*', '*')")
            held = catalog.get(state, "g")
        assert {labels for _, labels in held.graph.nodes(data="labels")} == {("__ALL__",)}
        assert set(held.orientations) == {"__ALL__"}
        assert held.graph.number_of_edges() == 5


class TestPageRank:
    async def test_default_iterations_not_converged_says_so(self, state, cypher, session_of):
        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            (row,) = await _call(state, "analyst", "CALL gds.pageRank.stats('g')")
        with pytest.raises(nx.PowerIterationFailedConvergence):
            nx.pagerank(_pets_and_vets(), max_iter=20, tol=1e-7)
        assert (row["didConverge"], row["ranIterations"]) == (False, 20)

    async def test_stream_matches_networkx(self, state, cypher, session_of):
        with session_of():
            await _call(
                state, "analyst", "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
            )
            rows = await _call(
                state, "analyst", "CALL gds.pageRank.stream('g', {maxIterations: 100})"
            )
        expected = nx.pagerank(_pets_and_vets(), alpha=0.85, max_iter=100, tol=1e-7)
        got = {r["nodeId"]: r["score"] for r in rows}
        assert got.keys() == expected.keys()
        for node, score in expected.items():
            assert got[node] == pytest.approx(score, abs=1e-9)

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
            held = catalog.get(state, "g")
            with pytest.raises(ApiError) as caught:
                await _call(
                    state, "analyst", "CALL gds.pageRank.mutate('g', {mutateProperty: 'pr'})"
                )
        assert row["nodePropertiesWritten"] == 6
        assert {n for n, d in held.graph.nodes(data=True) if "pr" in d["properties"]} == set(
            held.graph
        )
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
        got: dict[int, set[str]] = {}
        for r in rows:
            got.setdefault(r["componentId"], set()).add(r["nodeId"])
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
