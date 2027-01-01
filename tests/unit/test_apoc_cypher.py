# Copyright (c) 2026 Kenneth Stott
# Canary: 8a4f2d61-7b39-4c0e-9e52-1d6b3a8c7f04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2168: the APOC set over Cypher. A Cypher tool learns the graph's schema with
apoc.meta.data -- composed in a statement exactly as neo4j-graphrag (LangChain's Neo4jGraph)
writes it -- and is answered from the acting role's label map; an APOC function is its SQL
template, pushed down with the statement; an APOC name no function is bound to is refused."""

# Requirements: REQ-2168, REQ-442

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from provisa.api.data.cypher_commands import expand_functions, put_command_rows
from provisa.api.errors import ApiError
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_types import SchemaInput
from provisa.core.builtin_commands import declared
from provisa.cypher.parser import CypherParseError, parse_cypher
from provisa.gql.assembler import assemble_rows
from provisa.gql.ir import WithClause
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql

pytestmark = [pytest.mark.unit, pytest.mark.asyncio(loop_scope="session")]

# neo4j-graphrag 1.22 (langchain-neo4j 0.11's schema reader), verbatim.
NODE_PROPERTIES_QUERY = (
    "CALL apoc.meta.data({sample: $SAMPLE}) "
    "YIELD label, other, elementType, type, property "
    "WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node' "
    "AND NOT label IN $EXCLUDED_LABELS "
    "WITH label AS nodeLabel, collect({property:property, type:type}) AS properties "
    "RETURN {label: nodeLabel, properties: properties} AS output"
)
REL_PROPERTIES_QUERY = (
    "CALL apoc.meta.data({sample: $SAMPLE}) "
    "YIELD label, other, elementType, type, property "
    "WHERE NOT type = 'RELATIONSHIP' AND elementType = 'relationship' "
    "AND NOT label in $EXCLUDED_LABELS "
    "WITH label AS relType, collect({property:property, type:type}) AS properties "
    "RETURN {type: relType, properties: properties} AS output"
)
REL_QUERY = (
    "CALL apoc.meta.data({sample: $SAMPLE}) "
    "YIELD label, other, elementType, type, property "
    "WHERE type = 'RELATIONSHIP' AND elementType = 'node' "
    "UNWIND other AS other_node "
    "WITH * WHERE NOT label IN $EXCLUDED_LABELS "
    "AND NOT other_node IN $EXCLUDED_LABELS "
    "RETURN {start: label, type: property, end: toString(other_node)} AS output"
)
_EXCLUDED = ["_Bloom_Perspective_", "_Bloom_Scene_"]
_PARAMS = {"SAMPLE": 1000, "EXCLUDED_LABELS": _EXCLUDED}


def _node(label: str, table_id: int, types: dict[str, str]) -> NodeMapping:
    return NodeMapping(
        label=label,
        type_name=label,
        domain_label=None,
        table_label=label,
        table_id=table_id,
        source_id="pg",
        id_column="id",
        pk_columns=[],
        catalog_name="pg",
        schema_name="public",
        table_name=label.lower(),
        properties={p: p for p in types},
        property_types=tuple(types.items()),
    )


def _graph() -> CypherLabelMap:
    """What a role that reads Employees and Departments, but not Payroll, is served: its label
    map holds no Payroll."""
    employees = _node("Employees", 1, {"id": "integer", "name": "text", "dept_id": "integer"})
    departments = _node("Departments", 2, {"id": "integer", "title": "varchar(64)"})
    works_in = RelationshipMapping(
        rel_type="WORKS_IN",
        source_label="Employees",
        target_label="Departments",
        join_source_column="dept_id",
        join_target_column="id",
        field_name="dept",
    )
    return CypherLabelMap(
        nodes={"Employees": employees, "Departments": departments},
        relationships={"WORKS_IN": works_in},
        aliases={"WORKS_IN": [works_in]},
    )


@pytest.fixture
def state(monkeypatch):
    from provisa.security.inheritance import expand_grants

    graph = _graph()
    monkeypatch.setattr("provisa.bolt.apoc_meta._graph", lambda _state, _role: graph)
    shipped = declared()
    # The runtime build widens each grant to the roles inheriting it: reader inherits viewer, to
    # which the APOC set is granted; outsider inherits nothing.
    expand_grants(shipped, {"reader": ["reader", "viewer"], "outsider": ["outsider"]})
    return SimpleNamespace(
        roles={
            "reader": {"id": "reader", "capabilities": [], "domain_access": ["shelter", "meta"]},
            "outsider": {
                "id": "outsider",
                "capabilities": [],
                "domain_access": ["shelter", "meta"],
            },
        },
        tracked_functions={f["name"]: f for f in shipped},
        tracked_webhooks={},
        undefined_commands={},
        graph=graph,
        federation_engine=SimpleNamespace(dialect="duckdb"),
    )


async def _rows(query: str, state, role: str = "reader") -> list:
    """The statement's rows as answered: translated, bound for the role, its command rows put in
    place, run on DuckDB with its list parameter bound, and its maps decoded (REQ-345)."""
    sql_ast, ordered, graph_vars = cypher_to_sql(parse_cypher(query), state.graph, _PARAMS)
    sql_ast = expand_functions(sql_ast, role, state)
    sql = (await put_command_rows(sql_ast, role, state)).sql(dialect="postgres")
    assert ordered == ["EXCLUDED_LABELS"]
    engine_sql = sqlglot.transpile(sql, read="postgres", write="duckdb")[0]
    cur = duckdb.execute(engine_sql, [list(_EXCLUDED)])
    columns = [d[0] for d in cur.description]
    named = [dict(zip(columns, r, strict=True)) for r in cur.fetchall()]
    return [tuple(r.values()) for r in assemble_rows(named, graph_vars)]


async def test_graphrag_reads_each_label_and_its_properties(state):
    rows = await _rows(NODE_PROPERTIES_QUERY, state)
    assert {r[0]["label"] for r in rows} == {"Employees", "Departments"}
    employees = next(r[0] for r in rows if r[0]["label"] == "Employees")
    assert employees["properties"] == [
        {"property": "id", "type": "INTEGER"},
        {"property": "name", "type": "STRING"},
        {"property": "dept_id", "type": "INTEGER"},
    ]


async def test_graphrag_reads_each_relationship_and_its_ends(state):
    rows = await _rows(REL_QUERY, state)
    assert rows == [({"start": "Employees", "type": "WORKS_IN", "end": "Departments"},)]


async def test_graphrag_reads_no_relationship_properties_where_none_are_declared(state):
    assert await _rows(REL_PROPERTIES_QUERY, state) == []


async def test_what_the_role_does_not_read_is_absent(state):
    rows = await _rows(NODE_PROPERTIES_QUERY, state) + await _rows(REL_QUERY, state)
    assert "Payroll" not in repr(rows)


async def test_a_role_reaching_only_its_own_domain_calls_the_apoc_set_by_its_grant(state):
    # reader lists only shelter: every role reaches the meta domain the APOC set sits in, and
    # reader inherits viewer, to which it is granted.
    assert await _rows(REL_QUERY, state)


async def test_a_role_without_the_grant_cannot_call_it(state):
    with pytest.raises(ApiError) as refused:
        await _rows(NODE_PROPERTIES_QUERY, state, role="outsider")
    assert refused.value.code == "functions.unknown_command"


async def test_an_apoc_function_is_its_template_pushed_down_with_the_statement(state):
    sql_ast, _, _ = cypher_to_sql(
        parse_cypher("MATCH (e:Employees) RETURN apoc.text.join([e.name, 'x'], ', ') AS j"),
        state.graph,
        {},
    )
    sql = expand_functions(sql_ast, "reader", state).sql(dialect="postgres")
    assert "ARRAY_TO_STRING(ARRAY[" in sql
    assert "apoc.text.join(" not in sql.lower()


async def test_an_apoc_name_no_function_is_bound_to_is_refused_by_name(state):
    sql_ast, _, _ = cypher_to_sql(
        parse_cypher("MATCH (e:Employees) RETURN apoc.util.sleep(100) AS s"), state.graph, {}
    )
    with pytest.raises(ApiError) as refused:
        expand_functions(sql_ast, "reader", state)
    assert refused.value.code == "cypher.unknown_function"
    assert "apoc.util.sleep" in str(refused.value)


async def test_a_yield_naming_a_column_the_command_does_not_return_is_refused(state):
    query = "CALL apoc.meta.data({}) YIELD nope WHERE nope = 1 RETURN nope"
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), state.graph, {})
    with pytest.raises(ApiError, match="'nope' is not a column it returns"):
        await put_command_rows(sql_ast, "reader", state)


async def test_a_composed_call_names_what_it_yields(state):
    # Read without a YIELD (a VOID command's call takes none, REQ-2001); refused once the command
    # is known to answer columns.
    sql_ast, _, _ = cypher_to_sql(parse_cypher("CALL apoc.meta.data({}) RETURN 1"), state.graph, {})
    with pytest.raises(ApiError, match="name the columns it returns with YIELD"):
        await put_command_rows(sql_ast, "reader", state)


async def test_with_star_carries_every_variable_in_scope():
    ast = parse_cypher("UNWIND [1, 2] AS x UNWIND [3] AS y WITH * RETURN x, y")
    (with_clause,) = [s for s in ast.pipeline if isinstance(s, WithClause)]
    assert [i.name for i in with_clause.items] == ["x", "y"]


async def test_apoc_meta_schema_is_one_map_of_the_role_s_graph(state):
    from provisa.bolt.apoc_meta import meta_schema

    ((row,),) = [list(r.values()) for r in await meta_schema({}, state, "reader")]
    assert set(row) == {"Employees", "Departments", "WORKS_IN"}
    assert row["WORKS_IN"]["type"] == "relationship"
    assert row["Employees"]["relationships"]["WORKS_IN"]["labels"] == ["Departments"]
    assert row["Departments"]["properties"]["title"]["type"] == "STRING"


def _graph_beside_payroll(published: tuple[str, ...]) -> CypherLabelMap:
    """The graph of a role of ``staff`` alone, as the server builds it: served its own employees,
    related to finance's payroll, of which ``published`` is granted to it across domains."""

    def table(table_id: int, domain: str, name: str, columns: list[dict]) -> dict:
        return {
            "id": table_id,
            "table_name": name,
            "schema_name": "public",
            "source_id": "pg",
            "domain_id": domain,
            "columns": columns,
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }

    payroll = [
        {"column_name": c, "scope": "public", "visible_to": ["reader"]}
        if c in published
        else {"column_name": c, "scope": "domain", "visible_to": []}
        for c in ("id", "salary")
    ]
    tables = [
        table(1, "staff", "employees", [{"column_name": "id", "visible_to": ["reader"]}]),
        table(3, "finance", "payroll", payroll),
    ]
    paid_by = {
        "id": "paid-by",
        "source_table_id": 1,
        "target_table_id": 3,
        "source_column": "id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "alias": "PAID_BY",
        "computed_cypher_alias": None,
        "graphql_alias": "paid_by",
        "disable_cypher": False,
        "hide_target_meta": False,
    }
    ctx = build_context(
        SchemaInput(
            tables=tables,
            relationships=[paid_by],
            column_types={
                1: [ColumnMetadata("id", "integer", False)],
                3: [
                    ColumnMetadata("id", "integer", False),
                    ColumnMetadata("salary", "numeric", False),
                ],
            },
            naming_rules=[],
            role={"id": "reader", "capabilities": ["usage"], "domain_access": ["staff"]},
            domains=[{"id": "staff"}, {"id": "finance"}],
        )
    )
    return CypherLabelMap.from_schema(ctx, domain_access=["staff"], all_tables=tables)


async def test_apoc_meta_answers_for_a_node_reached_only_by_a_hop(state, monkeypatch):
    """REQ-442: a table of another domain that serves the role a column is in its graph: the
    procedures describe it by that column, with its type, and the relationship to it."""
    from provisa.bolt.apoc_meta import meta_data, meta_schema

    graph = _graph_beside_payroll(published=("id",))
    monkeypatch.setattr("provisa.bolt.apoc_meta._graph", lambda _state, _role: graph)

    rows = await meta_data({}, state, "reader")
    described = {(r["label"], r["property"], r["type"]) for r in rows}
    assert described == {
        ("Employees", "id", "INTEGER"),
        ("Payroll", "id", "INTEGER"),
        ("Employees", "PAID_BY", "RELATIONSHIP"),
    }
    assert "salary" not in repr(rows)
    ((value,),) = [list(r.values()) for r in await meta_schema({}, state, "reader")]
    assert {p: t["type"] for p, t in value["Payroll"]["properties"].items()} == {"id": "INTEGER"}


async def test_apoc_meta_is_silent_on_a_table_whose_every_hop_is_refused(state, monkeypatch):
    """REQ-442: a hop to a table the role is served no column of is refused, so the procedures
    describe neither the table, nor the key the hop would join on, nor the relationship."""
    from provisa.bolt.apoc_meta import meta_data, meta_schema

    graph = _graph_beside_payroll(published=())
    monkeypatch.setattr("provisa.bolt.apoc_meta._graph", lambda _state, _role: graph)

    rows = await meta_data({}, state, "reader")
    assert [(r["label"], r["property"], r["type"]) for r in rows] == [
        ("Employees", "id", "INTEGER")
    ]
    ((value,),) = [list(r.values()) for r in await meta_schema({}, state, "reader")]
    assert set(value) == {"Employees"} and value["Employees"]["relationships"] == {}


# --- the path expanders, compiled to the variable-length pattern they walk ---------------------


def _people() -> CypherLabelMap:
    people = _node("Person", 3, {"id": "integer", "name": "text", "friend_id": "integer"})
    knows = RelationshipMapping(
        rel_type="KNOWS",
        source_label="Person",
        target_label="Person",
        join_source_column="friend_id",
        join_target_column="id",
        field_name="friend",
    )
    return CypherLabelMap(
        nodes={"Person": people}, relationships={"KNOWS": knows}, aliases={"KNOWS": [knows]}
    )


def _sql(query: str) -> str:
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _people(), {})
    return sql_ast.sql(dialect="postgres")


async def test_subgraph_nodes_is_the_recursive_sql_of_its_variable_length_pattern():
    walked = _sql(
        "MATCH (n:Person {name: 'a'}) CALL apoc.path.subgraphNodes(n, {relationshipFilter: "
        "'KNOWS>', labelFilter: '+Person', minLevel: 1, maxLevel: 2}) YIELD node "
        "RETURN DISTINCT node.name AS name"
    )
    written = _sql(
        "MATCH (n:Person {name: 'a'}) MATCH (n:Person)-[:KNOWS*1..2]->(node:Person) "
        "RETURN DISTINCT node.name AS name"
    )
    assert walked == written
    assert "WITH RECURSIVE" in walked


async def test_an_undirected_walk_from_a_label_back_to_it_is_recursive_either_way():
    walked = _sql(
        "MATCH (n:Person {name: 'a'}) CALL apoc.path.subgraphNodes(n, {relationshipFilter: "
        "'KNOWS', labelFilter: '+Person', minLevel: 1, maxLevel: 2}) YIELD node "
        "RETURN DISTINCT node.name AS name"
    )
    written = _sql(
        "MATCH (n:Person {name: 'a'}) MATCH (n:Person)-[:KNOWS*1..2]-(node:Person) "
        "RETURN DISTINCT node.name AS name"
    )
    assert walked == written
    assert "WITH RECURSIVE" in walked


async def test_expand_binds_the_path_it_yields():
    walked = _sql(
        "MATCH (n:Person {name: 'a'}) CALL apoc.path.expand(n, '<KNOWS', '+Person', 1, 3) "
        "YIELD path "
        "RETURN count(path) AS paths"
    )
    assert "WITH RECURSIVE" in walked


@pytest.mark.parametrize(
    ("call", "refusal"),
    [
        ("apoc.path.expand(n, 'KNOWS', '+Company', 1, 2) YIELD path", "to the same label"),
        ("apoc.path.expand(n, 'KNOWS>', '', 1, 2) YIELD path", "the label the walk ends at"),
        ("apoc.path.expand(n, 'KNOWS>|<KNOWS', '+Person', 1, 2) YIELD path", "different"),
        ("apoc.path.expand(n, 'KNOWS>', '-Person', 1, 2) YIELD path", "blacklists"),
        ("apoc.path.expand(n, 'KNOWS>', '+Person', 1, -1) YIELD path", "unbounded"),
        (
            "apoc.path.subgraphNodes(n, {relationshipFilter: 'KNOWS>', labelFilter: '+Person'}) "
            "YIELD node",
            "unbounded",
        ),
        ("apoc.path.expand(n, 'KNOWS>', '+Person', 1, 2) YIELD node", "yields path"),
        ("apoc.path.expand(m, 'KNOWS>', '+Person', 1, 2) YIELD path", "matches with a label"),
    ],
)
async def test_a_walk_a_pattern_cannot_express_is_refused_naming_why(call, refusal):
    with pytest.raises(CypherParseError, match=refusal):
        parse_cypher(f"MATCH (n:Person) MATCH (m) CALL {call} RETURN 1 AS one")


async def test_apoc_meta_data_without_its_config_takes_the_default(state):
    # Older LangChain (langchain_community) calls apoc.meta.data() with no argument.
    query = (
        "CALL apoc.meta.data() YIELD label, other, elementType, type, property "
        "WHERE type = 'RELATIONSHIP' AND elementType = 'node' "
        "RETURN label, property"
    )
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), state.graph, {})
    sql = (await put_command_rows(sql_ast, "reader", state)).sql(dialect="postgres")
    engine_sql = sqlglot.transpile(sql, read="postgres", write="duckdb")[0]
    assert duckdb.sql(engine_sql).fetchall() == [("Employees", "WORKS_IN")]


async def test_a_function_the_engine_cannot_write_is_refused_by_name_before_anything_is_sent(state):
    state.federation_engine = SimpleNamespace(dialect="clickhouse")
    sql_ast, _, _ = cypher_to_sql(
        parse_cypher("MATCH (e:Employees) RETURN apoc.map.fromLists(['a'], [e.name]) AS m"),
        state.graph,
        {},
    )
    with pytest.raises(ApiError, match="apoc.map.fromLists isn't available on the clickhouse"):
        expand_functions(sql_ast, "reader", state)


async def test_a_source_that_cannot_write_a_function_leaves_the_statement_to_the_engine():
    from provisa.transpiler.router import _unwritable_function

    import sqlglot

    sql = "SELECT (MAP(keys, vals)) /* provisa:fn apoc_map_from_lists */ FROM t"
    # REQ-913: the router asks it of the statement's text and the tree it carries.
    tree = sqlglot.parse_one(sql, read="postgres")
    assert _unwritable_function(sql, "clickhouse", tree) is not None
    assert _unwritable_function(sql, "duckdb", tree) is None
    # Asked only of a statement that calls such a function.
    plain = "SELECT MAP(keys, vals) FROM t"
    assert (
        _unwritable_function(plain, "clickhouse", sqlglot.parse_one(plain, read="postgres")) is None
    )
