# Copyright (c) 2026 Kenneth Stott
# Canary: 90b6d3e7-2f14-4a8c-b5d1-7c0e93fa4826
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: ``gds.pageRank.write`` and ``gds.wcc.write`` set each node's result on the node, held
in the caller's graph session: read back by a MATCH, in the session's script (REQ-2446), gone with
the session, never sent to a source.

Each statement runs in the principal's real graph session on the control plane, its reads compiled
over the session's overlay and run on DuckDB, and its writes through ``graph_session.write``, as
Bolt runs them.
"""

# Requirements: REQ-2448, REQ-2446, REQ-2176

from __future__ import annotations

import pytest

from provisa.api import graph_session
from provisa.api.errors import ApiError
from provisa.compiler import temp_tables
from provisa.core.builtin_commands import declared
from provisa.gql.label_map import RelationshipMapping
from tests.unit import test_gds_procedures as gds
from tests.unit.ephemeral_harness import Session
from tests.unit.test_cypher_page_session import _state, dbs, ended  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="session")

_MODEL = {
    "Pet": (
        {"id": "integer", "name": "text", "vet_id": "integer", "grade": "integer"},
        "(1, 'rex', 10, 0), (2, 'fido', 10, 0), (3, 'tom', 11, 0)",
    ),
    "Vet": ({"id": "integer", "name": "text"}, "(10, 'ada'), (11, 'bo')"),
}
_TREATED_BY = RelationshipMapping("TREATED_BY", "Pet", "Vet", "vet_id", "id", "treated_by")
_PROJECT = "CALL gds.graph.project('g', ['Pet', 'Vet'], 'TREATED_BY')"
_SCORE = "CALL gds.pageRank.write('g', {writeProperty: 'score'})"
#: 1 - d for a pet; for a vet, 1 - d and d of each of its pets' score.
_SCORES = {"rex": 0.15, "fido": 0.15, "tom": 0.15, "ada": 0.405, "bo": 0.2775}


class Graph:
    """A principal's Cypher statements, each run in its graph session as Bolt runs one."""

    def __init__(self, h: Session, state) -> None:
        self.h = h
        self.state = state
        self.asked: list[str] = []

    async def execute(self, query, params, role, roles=None, internal=False, columnar=None):
        """``provisa.bolt.session._execute_cypher`` over the harness's DuckDB."""
        from provisa.cypher.parser import parse_cypher
        from provisa.ephemeral import seam
        from provisa.gql.assembler import assemble_rows, take_overrun, to_serializable
        from provisa.gql.graph_rewriter import apply_graph_rewrites
        from provisa.gql.translator import cypher_to_sql
        from provisa.graph_analytics import node_numbers
        from provisa.graph_analytics.columnar import _Gathering
        from provisa.transpiler.transpile import transpile_to_duckdb

        h, session = self.h, temp_tables.current()
        self.asked.append(query)

        async def read(statement, values):
            columns, rows, _ = await self.execute(statement, values, role, internal=True)
            return [dict(zip(columns, r, strict=True)) for r in rows]

        made = await graph_session.write(query, params, h.model, session, h.state, read, h.write)
        if made is not None:
            return (*await seam.rows_of(made, self.state, session, h.model), None)
        over = seam.label_map(h.model, session)
        sql, ordered, graph_vars = cypher_to_sql(parse_cypher(query, over), over, params)
        sql = seam.expand(apply_graph_rewrites(sql, graph_vars, over), over, h.model, session)
        put = await node_numbers.put(sql, self.state, role, over, ordered, params)
        ran = h.duck.execute(
            transpile_to_duckdb(put.tree.sql(dialect="postgres"), generated=True),
            [params[n] for n in put.ordered_params],
        )
        names = [d[0] for d in ran.description]
        raw = ran.fetchall()
        cap = self.state.roles[role].get("max_rows")  # the pipeline's row cap (REQ-005)
        if columnar is not None and not graph_vars:  # as columnar.answered answers one
            gathered = _Gathering(names)
            gathered.rows(raw[:cap])
            found = await gathered.finished(self.state, put.columns, columnar)
            return found.names, found, None
        raw = take_overrun([dict(zip(names, r, strict=True)) for r in raw[:cap]])
        rows = [to_serializable(r, keep_values=True) for r in assemble_rows(raw, graph_vars)]
        if not internal:
            rows = await seam.identified(rows, self.state, session, over)
        rows = await node_numbers.numbered(rows, put.columns, self.state)
        columns = list(raw[0]) if raw else names
        return columns, [[r[c] for c in columns] for r in rows], None

    async def run(self, query, user="ann", **params) -> list[dict]:
        from provisa.api.data.action_exec import run_cypher_call
        from provisa.cypher.command_call import parse_command_call
        from provisa.cypher.parser import writes_in

        async with graph_session.session_for(
            self.state, user, ["analyst"], writes=writes_in(query)
        ) as held:
            self.h.session = held.session
            call = parse_command_call(query, params)
            if call is not None:
                return (await run_cypher_call(call, self.state, "analyst"))[1]
            columns, rows, _ = await self.execute(query, params, "analyst")
            return [dict(zip(columns, r, strict=True)) for r in rows]

    async def held(self, prop="score", user="ann") -> dict[str, object]:
        """Each pet's and vet's ``prop``, by name."""
        out: dict[str, object] = {}
        for label in ("Pet", "Vet"):
            query = f"MATCH (n:{label}) RETURN n.name AS name, n.{prop} AS value"
            out.update((r["name"], r["value"]) for r in await self.run(query, user))
        return out

    async def script(self, user="ann") -> str:
        return await graph_session.script(self.state, user, ["analyst"])


@pytest.fixture
def g(dbs, ended, monkeypatch) -> Graph:  # noqa: F811
    from provisa.bolt import session as bolt
    from provisa.graph_analytics import node_numbers
    from provisa.transpiler.transpile import transpile_to_duckdb

    h = Session(monkeypatch, _MODEL, relationships=[_TREATED_BY])
    state = _state(dbs, h)
    state.roles["analyst"] |= {"capabilities": ["catalog_read"], "domain_access": ["sales", "meta"]}
    state.tracked_functions = {
        f["name"]: {**f, "visible_to": ["analyst"]}
        for f in declared()
        if f["name"].startswith(("gds_", "apoc_"))
    }
    state.tracked_webhooks, state.undefined_commands, state.ruled_columns = {}, {}, {}
    state.meta_roles, state.role_chains, state.rls_contexts = {}, {}, {}
    state.contexts = {"analyst": object()}
    state.federation_engine = gds._Engine()
    graph = Graph(h, state)

    async def rows(tree, values, _role, _state):
        sql = transpile_to_duckdb(tree.sql(dialect="postgres"), generated=False)
        return h.duck.execute(sql, values).fetchall()

    monkeypatch.setattr(bolt, "_bolt_label_map", lambda *_a: h.model)
    monkeypatch.setattr(bolt, "_execute_cypher", graph.execute)
    monkeypatch.setattr(node_numbers, "rows", rows)
    return graph


def _source(g: Graph) -> list[tuple]:
    tables = ("SELECT * FROM s.pet ORDER BY id", "SELECT * FROM s.vet ORDER BY id")
    return [r for sql in tables for r in g.h.duck.execute(sql).fetchall()]


async def test_a_score_is_written_read_back_scripted_and_gone_with_the_session(g):
    before = _source(g)
    await g.run(_PROJECT)
    (row,) = await g.run(_SCORE)
    assert row["nodePropertiesWritten"] == 5
    assert await g.held() == pytest.approx(_SCORES)
    # Nothing reached a source.
    assert g.h.sent == [] and _source(g) == before
    text = await g.script()
    assert text.count(";\n") == 2 and "SET n.score = [" in text and "0.405" in text
    await graph_session.clear(g.state, "ann")
    assert await g.held() == dict.fromkeys(_SCORES)
    assert await g.script() == ""


async def test_the_script_writes_the_scores_again(g):
    from provisa.cypher.parser import split_cypher_statements

    await g.run(_PROJECT)
    await g.run(_SCORE)
    text = await g.script()
    await graph_session.clear(g.state, "ann")
    for statement in split_cypher_statements(text):
        await g.run(statement, "bob")
    assert await g.held(user="bob") == pytest.approx(_SCORES)
    assert await g.script("bob") == text


async def test_page_rank_write_answers_neo4js_columns(g):
    await g.run(_PROJECT)
    (row,) = await g.run(_SCORE)
    assert set(row) == {
        "nodePropertiesWritten",
        "ranIterations",
        "didConverge",
        "preProcessingMillis",
        "computeMillis",
        "postProcessingMillis",
        "writeMillis",
        "centralityDistribution",
        "configuration",
    }
    assert row["didConverge"] is True and row["writeMillis"] >= 0
    assert row["configuration"]["writeProperty"] == "score"
    assert row["configuration"]["writeConcurrency"] == 4
    asked = f"{_SCORE} YIELD nodePropertiesWritten AS n"
    assert await g.run(asked) == [{"n": 5}]


async def test_wcc_write(g):
    await g.run(_PROJECT)
    (row,) = await g.run("CALL gds.wcc.write('g', {writeProperty: 'part'})")
    assert set(row) == {
        "componentCount",
        "nodePropertiesWritten",
        "preProcessingMillis",
        "computeMillis",
        "postProcessingMillis",
        "writeMillis",
        "componentDistribution",
        "configuration",
    }
    assert (row["componentCount"], row["nodePropertiesWritten"]) == (2, 5)
    part = await g.held("part")
    assert part["rex"] == part["fido"] == part["ada"] != part["tom"] == part["bo"]
    assert all(type(v) is int for v in part.values())


async def test_wcc_writes_no_component_smaller_than_asked(g):
    await g.run(_PROJECT)
    (row,) = await g.run("CALL gds.wcc.write('g', {writeProperty: 'part', minComponentSize: 3})")
    assert (row["componentCount"], row["nodePropertiesWritten"]) == (2, 3)
    part = await g.held("part")
    assert {n for n, v in part.items() if v is not None} == {"rex", "fido", "ada"}


async def test_a_second_run_writes_over_the_first(g):
    await g.run(_PROJECT)
    await g.run(_SCORE)
    await g.run("CALL gds.pageRank.write('g', {writeProperty: 'score', dampingFactor: 0})")
    assert await g.held() == pytest.approx(dict.fromkeys(_SCORES, 1.0))


async def test_the_sessions_own_nodes_take_it(g):
    await g.run("CREATE (:Note {k: 1}), ({k: 2})")
    nodes = "MATCH (n) WHERE n.k > 0 RETURN id(n) AS id"
    rels = "MATCH (n:Note) WHERE false RETURN id(n) AS source, id(n) AS target"
    await g.run("CALL gds.graph.project.cypher('own', $n, $r)", n=nodes, r=rels)
    (row,) = await g.run("CALL gds.pageRank.write('own', {writeProperty: 'rank'})")
    assert row["nodePropertiesWritten"] == 2
    rows = await g.run("MATCH (n) WHERE n.k > 0 RETURN n.k AS k, n.rank AS s ORDER BY k")
    assert rows == [{"k": 1, "s": pytest.approx(0.15)}, {"k": 2, "s": pytest.approx(0.15)}]


async def test_a_capped_role_has_every_node_written(g):
    await g.run(_PROJECT)
    g.state.roles["analyst"]["max_rows"] = 2
    try:
        (row,) = await g.run(_SCORE)
    finally:
        del g.state.roles["analyst"]["max_rows"]
    assert row["nodePropertiesWritten"] == 5
    assert await g.held() == pytest.approx(_SCORES)


async def test_more_nodes_than_one_statement_holds(g, monkeypatch):
    monkeypatch.setitem(g.state.roles["analyst"], "max_rows", 10_000)  # the product's default
    g.h.duck.execute("INSERT INTO s.pet SELECT i, 'p' || i, NULL, 1 FROM range(100, 1000) AS t(i)")
    await g.run(_PROJECT)
    g.asked.clear()
    (row,) = await g.run(_SCORE)
    assert row["nodePropertiesWritten"] == 905
    assert sum("SET n.score" in q and "(n:Pet)" in q for q in g.asked) == 2
    held = await g.run("MATCH (n:Pet) WHERE n.score > 0 RETURN count(n) AS n")
    assert held == [{"n": 903}]


async def test_each_statement_names_its_label(g):
    await g.run(_PROJECT)
    g.asked.clear()
    await g.run(_SCORE)
    assert all("MATCH (n:Pet)" in q or "MATCH (n:Vet)" in q for q in g.asked)


@pytest.mark.parametrize("prop", ["name", "grade", "Grade", "_id"])
async def test_a_property_of_the_model_is_refused_and_nothing_is_written(g, prop):
    before = _source(g)
    await g.run(_PROJECT)
    with pytest.raises(ApiError) as caught:
        await g.run(f"CALL gds.pageRank.write('g', {{writeProperty: '{prop}'}})")
    assert caught.value.code == "gds.write_property_governed"
    assert g.h.sent == [] and _source(g) == before
    assert await g.script() == ""


async def test_no_write_property_is_refused(g):
    await g.run(_PROJECT)
    with pytest.raises(ApiError) as caught:
        await g.run("CALL gds.wcc.write('g', {})")
    assert caught.value.code == "gds.write_property_missing"


async def test_a_session_bound_for_reading_refuses_it(g):
    from provisa.api.data.action_exec import run_cypher_call
    from provisa.cypher.command_call import parse_command_call

    await g.run(_PROJECT)
    call = parse_command_call(_SCORE, {})
    assert call is not None
    async with graph_session.session_for(g.state, "ann", ["analyst"], writes=False):
        with pytest.raises(ApiError) as caught:
            await run_cypher_call(call, g.state, "analyst")
    assert caught.value.code == "gds.write_in_a_read"
    assert await g.held() == dict.fromkeys(_SCORES)


async def test_past_the_sessions_bounds_it_is_refused_by_name(g, monkeypatch):
    from provisa.core import settings_registry

    await g.run(_PROJECT)
    held = settings_registry.value
    monkeypatch.setattr(
        settings_registry,
        "value",
        lambda key: 1 if key == "temp_tables.max_rows" else held(key),
    )
    with pytest.raises(ApiError) as caught:
        await g.run(_SCORE)
    assert caught.value.code == "gds.write_refused"


async def _paths(g: Graph, call: str, **params) -> dict[str, list[int]]:
    """The paths ``call`` answers, each by its nodes' names: the ids of its relationships."""
    rows = await g.run(f"{call} YIELD path", **params)
    return {
        "-".join(n["properties"]["name"] for n in r["path"]["nodes"]): [
            e["identity"] for e in r["path"]["edges"]
        ]
        for r in rows
    }


async def test_a_path_takes_the_sessions_own_relationships(g):
    """apoc's paths run over the graph the caller has now: its session's nodes, whatever labels
    they carry, the relationships it made between them and to the model's, and the model's."""
    await g.run(
        "MATCH (v:Vet {name: 'ada'}), (o:Vet {name: 'bo'}) "
        "CREATE (v)-[:NEAR {km: 2.0}]->(:Stop:Shelter {name: 'yard'})-[:NEAR {km: 0.5}]->"
        "({name: 'gate'})-[:NEAR {km: 1.0}]->(o)"
    )
    ((rex, bo),) = [
        tuple(r.values())
        for r in await g.run(
            "MATCH (p:Pet {name: 'rex'}), (o:Vet {name: 'bo'}) RETURN id(p), id(o)"
        )
    ]
    near = await _paths(g, "CALL apoc.path.spanningTree($n, {relationshipFilter: '>'})", n=rex)
    assert list(near) == [
        "rex",
        "rex-ada",
        "rex-ada-yard",
        "rex-ada-yard-gate",
        "rex-ada-yard-gate-bo",
    ]
    # A relationship of the model has its positive id, one of the session its negative one.
    first, *own = near["rex-ada-yard-gate-bo"]
    assert first > 0 and all(i < 0 for i in own) and len(set(own)) == 3
    back = await _paths(
        g, "CALL apoc.algo.allSimplePaths($n, $m, '<NEAR|<TREATED_BY', 4)", n=bo, m=rex
    )
    assert back == {"bo-gate-yard-ada-rex": [*reversed(own), first]}
    # Either of a node's labels finds it, and no node of either is passed.
    kept = "CALL apoc.path.spanningTree($n, {relationshipFilter: '>', labelFilter: '-Shelter'})"
    assert list(await _paths(g, kept, n=rex)) == ["rex", "rex-ada"]


# --- every algorithm that answers a value for each node ---------------------------------------------

_UNDIRECTED = (
    "CALL gds.graph.project('g', ['Pet', 'Vet'], {TREATED_BY: {orientation: 'UNDIRECTED'}})"
)
#: Each algorithm's Neo4j name, the column its stream answers a node's value in, and whether it
#: runs on undirected relationships only.
_NODE_ALGORITHMS = [
    ("pageRank", "score", False),
    ("articleRank", "score", False),
    ("eigenvector", "score", False),
    ("betweenness", "score", False),
    ("closeness", "score", False),
    ("closeness.harmonic", "score", False),
    ("degree", "score", False),
    ("wcc", "componentId", False),
    ("scc", "componentId", False),
    ("labelPropagation", "communityId", False),
    ("louvain", "communityId", False),
    ("leiden", "communityId", True),
    ("triangleCount", "triangleCount", True),
    ("localClusteringCoefficient", "localClusteringCoefficient", True),
    ("kcore", "coreValue", True),
]


async def _streamed(g: Graph, call: str, column: str) -> dict[str, object]:
    """Each node's ``column`` of the stream ``call``, by the node's name."""
    names = {
        r["id"]: r["name"]
        for label in ("Pet", "Vet")
        for r in await g.run(f"MATCH (n:{label}) RETURN id(n) AS id, n.name AS name")
    }
    return {names[r["nodeId"]]: r[column] for r in await g.run(call)}


def _declared_columns(callable_name: str) -> list[str]:
    (command,) = [c for c in declared() if c.get("binding", {}).get("callable") == callable_name]
    return [c["name"] for c in command["output_columns"]]


@pytest.mark.parametrize(("name", "column", "undirected"), _NODE_ALGORITHMS)
async def test_each_algorithm_writes_what_its_stream_answers(g, name, column, undirected):
    await g.run(_UNDIRECTED if undirected else _PROJECT)
    streamed = await _streamed(g, f"CALL gds.{name}.stream('g')", column)
    (row,) = await g.run(f"CALL gds.{name}.write('g', {{writeProperty: 'w'}})")
    assert row["nodePropertiesWritten"] == 5
    assert row["configuration"]["writeProperty"] == "w"
    assert await g.held("w") == pytest.approx(streamed)
    # Neo4j's columns: those of mutate, writeMillis for mutateMillis, and postProcessingMillis.
    mutated = set(_declared_columns(f"gds.{name}.mutate")) - {"mutateMillis"}
    assert set(row) == set(_declared_columns(f"gds.{name}.write"))
    assert set(row) == mutated | {"writeMillis", "postProcessingMillis"}


@pytest.mark.parametrize(("name", "_column", "undirected"), _NODE_ALGORITHMS)
async def test_each_algorithm_refuses_a_property_of_the_model(g, name, _column, undirected):
    before = _source(g)
    await g.run(_UNDIRECTED if undirected else _PROJECT)
    with pytest.raises(ApiError) as caught:
        await g.run(f"CALL gds.{name}.write('g', {{writeProperty: 'name'}})")
    assert caught.value.code == "gds.write_property_governed"
    assert g.h.sent == [] and _source(g) == before
    assert await g.script() == ""


async def test_louvain_writes_each_levels_community_when_asked(g):
    await g.run(_PROJECT)
    streamed = await _streamed(
        g,
        "CALL gds.louvain.stream('g', {includeIntermediateCommunities: true})",
        "intermediateCommunityIds",
    )
    (row,) = await g.run(
        "CALL gds.louvain.write('g', {writeProperty: 'c', includeIntermediateCommunities: true})"
    )
    assert row["nodePropertiesWritten"] == 5
    held = await g.held("c")
    assert held == streamed and all(isinstance(v, list) for v in held.values())


async def test_label_propagation_writes_no_community_smaller_than_asked(g):
    await g.run(_PROJECT)
    (row,) = await g.run(
        "CALL gds.labelPropagation.write('g', {writeProperty: 'c', minCommunitySize: 3})"
    )
    held = await g.held("c")
    kept = {n for n, v in held.items() if v is not None}
    assert row["nodePropertiesWritten"] == len(kept) == 3
    assert len({held[n] for n in kept}) == 1
