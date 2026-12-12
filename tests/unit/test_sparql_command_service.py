# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9a6e15-b7f0-4d83-8e46-91d05ba3c7f8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2402: SPARQL calls a system command through a SERVICE clause naming it, its arguments given
as triples, and its rows are the clause's solutions.

The commands are the graph walks of test_path_commands, run over its customers, orders and
products; each query is compiled, its command run through the one command invocation, and the
statement run on the same DuckDB. What SQL answers for the same call is what SPARQL must.
"""

# Requirements: REQ-2402

from __future__ import annotations

import dataclasses
import json

import pytest

from provisa.api.data.cypher_commands import put_service_rows
from provisa.api.data.sparql_commands import commands_of
from provisa.api.errors import ApiError
from provisa.gql.assembler import assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.update import update_refusal
from provisa.sparql_query.vocabulary import Grounding, build_vocabulary
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit import test_path_commands as walks

# The walks' fixtures: the DuckDB, the Cypher reads the commands make, the registered commands.
cypher = walks.cypher
reads = walks.reads
state = walks.state

BASE = "https://data.example.com"
PREFIXES = f"""
PREFIX cust: <{BASE}/vocab/shop/customers#>
PREFIX prod: <{BASE}/vocab/shop/products#>
"""
_ENDS = (
    '[] provisa:start_label "Customer" ; provisa:start_key "1" ; '
    'provisa:end_label "Product" ; provisa:end_key "7"'
)
SHORTEST = f"SERVICE <urn:provisa:command:provisa.shortest_path> {{ {_ENDS} }}"
#: From customer 1: order 10, product 7, order 11, customer 2, one hop apart each.
NEIGHBORS = (
    "SERVICE <urn:provisa:command:provisa.neighbors> "
    '{ [] provisa:label "Customer" ; provisa:key "1" ; provisa:hops 4 }'
)


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


def _model(*, orders: bool = True) -> CypherLabelMap:
    graph = walks._graph(orders=orders)
    nodes = {k: dataclasses.replace(nm, domain_id="shop") for k, nm in graph.nodes.items()}
    return CypherLabelMap(
        nodes=nodes,
        relationships=graph.relationships,
        nodes_by_table={nm.table_label: [k] for k, nm in nodes.items()},
    )


_TYPES = {
    (label, prop): "VARCHAR" if prop == "name" else "INTEGER"
    for label, nm in _model().nodes.items()
    for prop in nm.properties
}


def _compiled(query: str, state, role: str = "analyst"):
    graph = _model(orders=role != "no_orders")
    vocab = build_vocabulary(graph, BASE, _TYPES, Grounding())
    return compile_sparql(PREFIXES + query, vocab, graph, commands_of(state, role)), graph


async def _answer(reads, query: str, state, role: str = "analyst") -> list[dict]:
    compiled, graph = _compiled(query, state, role)
    if compiled.empty:
        return []
    assert compiled.ast is not None
    tree, _, graph_vars = cypher_to_sql(compiled.ast, graph, {})
    tree = await put_service_rows(apply_graph_rewrites(tree, graph_vars, graph), role, state)
    cur = reads.execute(transpile_to_duckdb(tree.sql(dialect="postgres"), generated=True))
    names = [d[0] for d in cur.description]
    rows = assemble_rows(take_cut([dict(zip(names, r)) for r in cur.fetchall()], []), graph_vars)
    if compiled.form == "ASK":
        return rows
    return [{v: r[v] and r[v]["literal"] for v in compiled.variables} for r in rows]


_WALK_CALLS = {
    "provisa.shortest_path": (
        "provisa.shortest_path('Customer', '1', 'Product', '7')",
        _ENDS,
        "?path ?step",
    ),
    "provisa.paths": (
        "provisa.paths('Customer', '2', 'Product', '7', 3)",
        '[] provisa:start_label "Customer" ; provisa:start_key "2" ; '
        'provisa:end_label "Product" ; provisa:end_key "7" ; provisa:max_hops 3',
        "?path ?step",
    ),
    "provisa.neighbors": (
        "provisa.neighbors('Customer', '1', '', 'both', 3)",
        '[] provisa:label "Customer" ; provisa:key "1" ; provisa:hops 3',
        "?hops ?label ?key",
    ),
}


@pytest.mark.parametrize("name", list(_WALK_CALLS))
async def test_a_service_answers_the_rows_sql_answers(state, cypher, reads, name):
    sql, arguments, order = _WALK_CALLS[name]
    expected = await walks._sql(f"SELECT * FROM {sql}", "analyst", state)
    assert expected
    query = f"SELECT * WHERE {{ SERVICE <urn:provisa:command:{name}> {{ {arguments} }} }}"
    got = await _answer(reads, f"{query} ORDER BY {order}", state)
    # The columns in their declared order, an unbound one (the start step's relationship) null.
    assert [list(r) for r in got] == [list(r) for r in expected]
    assert got == expected


async def test_a_column_answers_under_its_declared_type(state, cypher, reads):
    compiled, graph = _compiled(f"SELECT ?step ?key WHERE {{ {SHORTEST} }} ORDER BY ?step", state)
    assert compiled.ast is not None
    tree, _, graph_vars = cypher_to_sql(compiled.ast, graph, {})
    tree = await put_service_rows(tree, "analyst", state)
    cur = reads.execute(transpile_to_duckdb(tree.sql(dialect="postgres"), generated=True))
    step, key = (json.loads(v) if isinstance(v, str) else v for v in cur.fetchall()[0][:2])
    assert step["datatype"].endswith("#integer") and step["literal"] == 0
    assert key["literal"] == "1"
    assert graph_vars


async def test_the_rows_are_filtered_grouped_and_limited_as_any_solutions_are(state, cypher, reads):
    got = await _answer(
        reads, f'SELECT ?step WHERE {{ {SHORTEST} FILTER(?label = "Order") }}', state
    )
    assert got == [{"step": 1}]
    got = await _answer(
        reads,
        f"SELECT ?label (COUNT(?key) AS ?n) WHERE {{ {NEIGHBORS} }} GROUP BY ?label ORDER BY ?label",
        state,
    )
    assert got == [
        {"label": "Customer", "n": 1},
        {"label": "Order", "n": 2},
        {"label": "Product", "n": 1},
    ]
    got = await _answer(
        reads, f"SELECT ?key WHERE {{ {SHORTEST} }} ORDER BY DESC(?step) LIMIT 1", state
    )
    assert got == [{"key": "7"}]
    assert len(await _answer(reads, f"ASK {{ {SHORTEST} }}", state)) == 1


async def test_the_rows_join_the_patterns_beside_them(state, cypher, reads):
    got = await _answer(
        reads,
        f'SELECT ?name WHERE {{ {SHORTEST} ?p prod:id ?id ; prod:name ?name FILTER(STR(?id) = ?key && ?label = "Product") }}',
        state,
    )
    assert got == [{"name": "p7"}]
    # A column is the pattern's variable of its name: ?hops is the customer's id too.
    got = await _answer(
        reads,
        f"SELECT DISTINCT ?hops ?name WHERE {{ ?c cust:name ?name ; cust:id ?hops . {NEIGHBORS} }} "
        "ORDER BY ?hops",
        state,
    )
    assert got == [{"hops": 1, "name": "c1"}, {"hops": 2, "name": "c2"}]


@pytest.mark.parametrize(
    "where",
    [
        f"{SHORTEST} ?p prod:id ?id ; prod:name ?name FILTER(STR(?id) = ?key)",
        f"?p prod:id ?id ; prod:name ?name FILTER(STR(?id) = ?key && ?name != '#') {SHORTEST}",
        f"?p <{BASE}/vocab/shop/products#id> ?id ; prod:name ?name {SHORTEST} FILTER(STR(?id) = ?key)",
    ],
)
async def test_a_service_on_one_line_with_a_hash_is_read(state, cypher, reads, where):
    # The # of an IRI or a string begins no comment.
    line = PREFIXES.replace("\n", " ") + f"SELECT ?step ?name WHERE {{ {where} }}"
    graph = _model()
    vocab = build_vocabulary(graph, BASE, _TYPES, Grounding())
    compiled = compile_sparql(line, vocab, graph, commands_of(state, "analyst"))
    assert compiled.variables == ["step", "name"]
    got = await _answer(reads, f"SELECT ?step ?name WHERE {{ {where} }}", state)
    assert got == [{"step": 2, "name": "p7"}]


def test_an_update_on_one_line_reads_its_service(state, cypher):
    update = f"{PREFIXES} INSERT {{ ?s cust:name ?key }} WHERE {{ ?s cust:id ?id {SHORTEST} }}"
    assert update_refusal(update.replace("\n", " ")) is None


async def test_an_optional_reads_the_rows_it_extends(state, cypher, reads):
    got = await _answer(
        reads,
        f"SELECT DISTINCT ?hops ?name WHERE {{ {NEIGHBORS} "
        "OPTIONAL { ?c cust:id ?hops ; cust:name ?name } } ORDER BY ?hops",
        state,
    )
    assert got == [
        {"hops": 1, "name": "c1"},
        {"hops": 2, "name": "c2"},
        {"hops": 3, "name": None},
        {"hops": 4, "name": None},
    ]


async def test_an_exists_and_a_minus_read_the_rows(state, cypher, reads):
    query = "SELECT DISTINCT ?hops WHERE {{ {} {} }} ORDER BY ?hops"
    pattern = "{ ?c cust:id ?hops }"
    got = await _answer(reads, query.format(NEIGHBORS, f"FILTER EXISTS {pattern}"), state)
    assert got == [{"hops": 1}, {"hops": 2}]
    got = await _answer(reads, query.format(NEIGHBORS, f"MINUS {pattern}"), state)
    assert got == [{"hops": 3}, {"hops": 4}]


async def test_a_column_a_row_leaves_unbound_joins_any_value(state, cypher, reads):
    # SPARQL 18.3: an unbound variable is compatible with every binding, and takes it.
    got = await _answer(
        reads,
        f'SELECT ?step ?relationship WHERE {{ {SHORTEST} VALUES ?relationship {{ "PLACED_BY" }} }} '
        "ORDER BY ?step",
        state,
    )
    assert got == [
        {"step": 0, "relationship": "PLACED_BY"},
        {"step": 1, "relationship": "PLACED_BY"},
    ]


async def test_two_commands_join_on_the_columns_they_share(state, cypher, reads):
    got = await _answer(
        reads, f"SELECT ?step ?hops ?key WHERE {{ {SHORTEST} {NEIGHBORS} }} ORDER BY ?step", state
    )
    # label, key and relationship alike: both walks reach order 10 and product 7 the same way.
    assert got == [
        {"step": 1, "hops": 1, "key": "10"},
        {"step": 2, "hops": 2, "key": "7"},
    ]


async def test_a_clause_is_called_once_whatever_the_query_is_read_as(state, cypher, reads):
    # ?x is of each class in turn: a UNION ALL part per class, one call for all of them.
    got = await _answer(
        reads,
        f"SELECT ?n WHERE {{ {SHORTEST} {{ ?x cust:name ?n }} UNION {{ ?x prod:name ?n }} }}",
        state,
    )
    assert len(got) == 3 * 4
    assert len(cypher.sent) == 1


async def test_a_role_that_cannot_read_orders_gets_no_solution(state, cypher, reads):
    query = f"SELECT * WHERE {{ {SHORTEST} }}"
    assert await _answer(reads, query, state, "no_orders") == []


async def test_a_command_the_role_may_not_use_reads_as_unregistered(state, cypher):
    for role, name in (("outsider", "provisa.shortest_path"), ("analyst", "provisa.nothing")):
        with pytest.raises(ApiError) as refused:
            _compiled(
                f"SELECT * WHERE {{ SERVICE <urn:provisa:command:{name}> {{ {_ENDS} }} }}",
                state,
                role,
            )
        assert refused.value.code == "functions.unknown_command"
    assert cypher.sent == []


@pytest.mark.parametrize(
    ("body", "names"),
    [
        (f"{_ENDS} ; provisa:nope 1", "'nope'"),
        ('[] provisa:start_label "Customer"', "'start_key'"),
    ],
)
async def test_arguments_the_command_does_not_take_are_refused_by_name(state, cypher, body, names):
    with pytest.raises(ApiError) as refused:
        _compiled(
            f"SELECT * WHERE {{ SERVICE <urn:provisa:command:provisa.shortest_path> {{ {body} }} }}",
            state,
        )
    assert names in refused.value.detail
    assert cypher.sent == []


async def test_a_value_of_another_type_is_refused_by_name(state, cypher, reads):
    service = SHORTEST.replace(_ENDS, f'{_ENDS} ; provisa:max_hops "two"')
    with pytest.raises(ApiError, match="max_hops"):
        await _answer(reads, f"SELECT * WHERE {{ {service} }}", state)
    assert cypher.sent == []


@pytest.mark.parametrize(
    ("where", "says"),
    [
        ("SERVICE <https://query.wikidata.org/sparql> { ?s ?p ?o }", "urn:provisa:command:NAME"),
        ("SERVICE ?where { ?s ?p ?o }", "urn:provisa:command:NAME"),
        (SHORTEST.replace("SERVICE", "SERVICE SILENT"), "SILENT"),
        (SHORTEST.replace('"1"', "?key"), "provisa:start_key"),
        (SHORTEST.replace("[]", "cust:one"), "[] provisa:ARGUMENT value"),
        (SHORTEST.replace(_ENDS, f"{_ENDS} FILTER(1 = 1)"), "arguments alone"),
        (SHORTEST.replace(_ENDS, f'{_ENDS} ; provisa:end_key "8"'), "given twice"),
        (f"?c cust:id ?id OPTIONAL {{ {SHORTEST} }}", "OPTIONAL"),
        (f"?c cust:id ?id MINUS {{ {SHORTEST} }}", "MINUS"),
        (f"{SHORTEST} ?key cust:id ?id", "?key is a column"),
    ],
)
async def test_a_service_that_cannot_be_read_is_refused_by_name(state, cypher, where, says):
    with pytest.raises(CypherTranslateError) as refused:
        _compiled(f"SELECT * WHERE {{ {where} }}", state)
    assert says in str(refused.value)
    assert cypher.sent == []


async def test_a_command_that_changes_data_or_declares_no_columns_is_refused(state, cypher):
    command = state.tracked_functions["provisa.shortest_path"]
    changed = {**command, "kind": "mutation"}
    state.tracked_functions["provisa.shortest_path"] = changed
    with pytest.raises(CypherTranslateError, match="changes data"):
        _compiled(f"SELECT * WHERE {{ {SHORTEST} }}", state)
    state.tracked_functions["provisa.shortest_path"] = {**command, "output_columns": []}
    with pytest.raises(CypherTranslateError, match="declares no output columns"):
        _compiled(f"SELECT * WHERE {{ {SHORTEST} }}", state)


async def test_an_explain_runs_no_command(state, cypher, monkeypatch):
    from types import SimpleNamespace

    from provisa.api.rest import sparql_router

    compiled, graph = _compiled(f"SELECT * WHERE {{ {SHORTEST} }}", state)
    monkeypatch.setattr("provisa.compiler.sql_rewrite.make_semantic_sql", lambda tree, ctx: tree)
    read = SimpleNamespace(graph=graph, expand=lambda tree: tree)
    answer = await sparql_router.semantic_statement(
        "SELECT", compiled, read, SimpleNamespace(context=None), "analyst", state
    )
    assert json.loads(answer.body)["code"] == "sparql.not_explainable"  # type: ignore[union-attr]
    assert cypher.sent == []
