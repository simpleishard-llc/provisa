# Copyright (c) 2026 Kenneth Stott
# Canary: 3f7a6498-5915-4324-bb3f-19e6af544652
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2402: provisa.shortest_path, provisa.neighbors and provisa.paths, the graph walks as system
commands.

Each is called through the one command invocation (SQL here, and the MCP tool of the same name,
which only calls it) and walks through the Cypher path compiler: the pattern it writes is parsed,
translated and run as Cypher's own is. The caller's graph and its reads are a label map and an
in-memory DuckDB here: customers 1 and 2, orders 10 (customer 1, product 7), 11 (customer 2,
product 7) and 12 (customer 2, product 8), and products 7 and 8. A caller that cannot read orders
has a graph without them. Cypher and Bolt walk natively: the commands are not bound there.
"""

# Requirements: REQ-2402

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest

from provisa.api.errors import ApiError
from provisa.api.mcp import tool_commands
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.pgwire.client_statement import ClientStatement
from tests.helpers import RendersTrees

_WALKS = ("provisa.shortest_path", "provisa.neighbors", "provisa.paths")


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


def _rel(rel_type: str, src: str, tgt: str, col: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=rel_type,
        source_label=src,
        target_label=tgt,
        join_source_column=col,
        join_target_column="id",
        field_name=rel_type.lower(),
    )


def _graph(*, orders: bool = True) -> CypherLabelMap:
    nodes = {
        "Customer": _node("Customer", "customers", 1, ["name"]),
        "Product": _node("Product", "products", 3, ["name"]),
    }
    rels = {}
    if orders:
        nodes["Order"] = _node("Order", "orders", 2, ["customer_id", "product_id"])
        rels = {
            "PLACED_BY": _rel("PLACED_BY", "Order", "Customer", "customer_id"),
            "OF_PRODUCT": _rel("OF_PRODUCT", "Order", "Product", "product_id"),
        }
    return CypherLabelMap(nodes=nodes, relationships=rels)


@pytest.fixture
def reads():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    con.execute("CREATE TABLE pg.public.customers (id INTEGER, name VARCHAR)")
    con.execute(
        "CREATE TABLE pg.public.orders (id INTEGER, customer_id INTEGER, product_id INTEGER)"
    )
    con.execute("CREATE TABLE pg.public.products (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO pg.public.customers VALUES (1, 'c1'), (2, 'c2')")
    con.execute("INSERT INTO pg.public.orders VALUES (10, 1, 7), (11, 2, 7), (12, 2, 8)")
    con.execute("INSERT INTO pg.public.products VALUES (7, 'p7'), (8, 'p8')")
    return con


@pytest.fixture
def cypher(monkeypatch, reads):
    """Every Cypher read: the caller's graph (``analyst`` reads orders, ``no_orders`` does not),
    compiled by the path compiler and run on the DuckDB; the statements it was sent."""
    from provisa.bolt import session
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.assembler import assemble_rows, take_overrun, to_serializable
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql
    from provisa.transpiler.transpile import transpile_to_duckdb

    graphs = {"analyst": _graph(), "no_orders": _graph(orders=False)}
    sent: list[tuple[str, dict, str]] = []

    def label_map(_ctx, role, include_ops, _state):
        assert include_ops
        return graphs[role]

    async def execute(query, params, role, roles=None):
        assert roles == [role]
        sent.append((query, params, role))
        graph = graphs[role]
        sql_ast, ordered, graph_vars = cypher_to_sql(parse_cypher(query, graph), graph, params)
        sql = apply_graph_rewrites(sql_ast, graph_vars, graph).sql(dialect="postgres")
        cur = reads.execute(transpile_to_duckdb(sql, generated=False), [params[n] for n in ordered])
        names = [d[0] for d in cur.description]
        raw = take_overrun([dict(zip(names, r)) for r in cur.fetchall()])
        rows = [to_serializable(r, keep_values=True) for r in assemble_rows(raw, graph_vars)]
        columns = list(raw[0]) if raw else ["p"]
        return columns, [[r[c] for c in columns] for r in rows], None

    monkeypatch.setattr(session, "_bolt_label_map", label_map)
    monkeypatch.setattr(session, "_execute_cypher", execute)
    return SimpleNamespace(sent=sent, run=execute)


class _Engine(RendersTrees):
    """The federation engine a command's declared columns are governed on: DuckDB in process."""

    dialect = "duckdb"

    def address_replicas(self, sql):
        return sql  # the governed rows are in the statement itself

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
        if fn["name"] in _WALKS:
            # as the build widens viewer's grant to the roles inheriting it
            fn["visible_to"] = ["analyst", "no_orders"]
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
        contexts={"analyst": SimpleNamespace(), "no_orders": SimpleNamespace()},
        roles={
            "analyst": {"id": "analyst", **role},
            "no_orders": {"id": "no_orders", **role},
            "outsider": {"id": "outsider", **role},
        },
        federation_engine=_Engine(),
    )


async def _sql(sql: str, role: str, state) -> list[dict] | None:
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    result = await maybe_invoke_registered_function(ClientStatement(sql), role, state)
    if result is None:
        return None
    return [dict(zip(result.column_names, row)) for row in result.rows]


def _step(path: int, step: int, label: str, key: str, rel: str | None) -> dict:
    return {"path": path, "step": step, "label": label, "key": key, "relationship": rel}


# customer 1 -> order 10 -> product 7
_C1_TO_P7 = [
    _step(1, 0, "Customer", "1", None),
    _step(1, 1, "Order", "10", "PLACED_BY"),
    _step(1, 2, "Product", "7", "OF_PRODUCT"),
]


class TestShortestPath:
    async def test_sql_and_mcp_answer_the_same_steps(self, state, cypher):
        in_sql = await _sql(
            "SELECT * FROM provisa.shortest_path('Customer', '1', 'Product', '7')", "analyst", state
        )
        in_mcp = await tool_commands.call(
            state,
            "analyst",
            "shortest_path",
            {"start_label": "Customer", "start_key": "1", "end_label": "Product", "end_key": "7"},
        )
        assert in_sql == in_mcp == _C1_TO_P7

    async def test_the_steps_are_cypher_shortest_paths_for_the_same_ends(self, state, cypher):
        in_sql = await _sql(
            "SELECT * FROM provisa.shortest_path('Customer', '2', 'Product', '8')", "analyst", state
        )
        _columns, rows, _ = await cypher.run(
            "MATCH p = shortestPath((a:Customer {id: 2})-[*]-(b:Product {id: 8})) RETURN p",
            {},
            "analyst",
            roles=["analyst"],
        )
        ((path,),) = rows
        native = [
            (n["label"], str(n["properties"]["id"]), r)
            for n, r in zip(path["nodes"], [None, *(e["type"] for e in path["edges"])])
        ]
        assert [(r["label"], r["key"], r["relationship"]) for r in in_sql] == native
        assert native == [
            ("Customer", "2", None),
            ("Order", "12", "PLACED_BY"),
            ("Product", "8", "OF_PRODUCT"),
        ]

    async def test_it_compiles_through_cypher_shortest_path_as_the_caller(self, state, cypher):
        await _sql(
            "SELECT * FROM provisa.shortest_path('Customer', '1', 'Product', '7', "
            "'PLACED_BY,OF_PRODUCT', 'both', 3)",
            "analyst",
            state,
        )
        ((query, params, role),) = cypher.sent
        assert "shortestPath((a:Customer)-[:PLACED_BY|OF_PRODUCT*..3]-(b:Product))" in query
        assert params == {"start": "1", "end": "7"} and role == "analyst"

    async def test_all_shortest_paths_answers_each_numbered(self, state, cypher):
        rows = await _sql(
            "SELECT * FROM provisa.shortest_path('Customer', '1', 'Customer', '2', '', 'both', "
            "NULL, true)",
            "analyst",
            state,
        )
        ((query, _, _),) = cypher.sent
        assert "allShortestPaths(" in query
        assert rows == [
            _step(1, 0, "Customer", "1", None),
            _step(1, 1, "Order", "10", "PLACED_BY"),
            _step(1, 2, "Product", "7", "OF_PRODUCT"),
            _step(1, 3, "Order", "11", "OF_PRODUCT"),
            _step(1, 4, "Customer", "2", "PLACED_BY"),
        ]

    async def test_no_path_answers_zero_rows(self, state, cypher, reads):
        reads.execute("DELETE FROM pg.public.orders WHERE id = 10")
        rows = await _sql(
            "SELECT * FROM provisa.shortest_path('Customer', '1', 'Product', '7')", "analyst", state
        )
        assert rows == []

    async def test_the_hop_limit_is_applied(self, state, cypher):
        rows = await _sql(
            "SELECT * FROM provisa.shortest_path('Customer', '1', 'Product', '7', '', 'both', 1)",
            "analyst",
            state,
        )
        assert rows == []

    async def test_a_relationship_the_caller_cannot_read_is_not_walked(self, state, cypher):
        # Customer and product are joined only through orders, which this caller cannot read.
        rows = await _sql(
            "SELECT * FROM provisa.shortest_path('Customer', '1', 'Product', '7')",
            "no_orders",
            state,
        )
        assert rows == []

    async def test_a_label_the_caller_cannot_read_is_refused_by_name(self, state, cypher):
        with pytest.raises(ApiError) as refused:
            await _sql(
                "SELECT * FROM provisa.shortest_path('Order', '10', 'Product', '7')",
                "no_orders",
                state,
            )
        assert (refused.value.status_code, refused.value.code) == (404, "graph.unknown_label")
        assert "'Order'" in refused.value.detail
        assert cypher.sent == []

    @pytest.mark.parametrize(
        ("call", "code", "named"),
        [
            ("'Ghost', '1', 'Product', '7'", "graph.unknown_label", "'Ghost'"),
            ("'Customer', '1', 'Ghost', '7'", "graph.unknown_label", "'Ghost'"),
            ("'Customer', '1', 'Product', '7', 'SHIPS'", "graph.unknown_relationship", "'SHIPS'"),
            ("'Customer', '1', 'Product', '7', '', 'up'", "graph.unknown_direction", "'up'"),
            ("'Customer', '1', 'Product', '7', '', 'both', 0", "graph.hops_below_one", "max_hops"),
        ],
    )
    async def test_an_argument_the_graph_does_not_hold_is_refused_by_name(
        self, state, cypher, call, code, named
    ):
        sql = f"SELECT * FROM provisa.shortest_path({call})"
        with pytest.raises(ApiError) as in_sql:
            await _sql(sql, "analyst", state)
        assert in_sql.value.code == code and named in in_sql.value.detail
        assert cypher.sent == []

    async def test_a_role_not_granted_it_is_refused_on_sql_and_mcp(self, state, cypher):
        sql = "SELECT * FROM provisa.shortest_path('Customer', '1', 'Product', '7')"
        assert await _sql(sql, "outsider", state) is None
        with pytest.raises(ApiError, match="Unknown command"):
            await tool_commands.call(
                state,
                "outsider",
                "shortest_path",
                {
                    "start_label": "Customer",
                    "start_key": "1",
                    "end_label": "Product",
                    "end_key": "7",
                },
            )
        assert cypher.sent == []


class TestNeighbors:
    async def test_one_row_per_node_reached_with_its_fewest_hops(self, state, cypher):
        rows = await _sql(
            "SELECT * FROM provisa.neighbors('Customer', '1', '', 'both', 3)", "analyst", state
        )
        in_mcp = await tool_commands.call(
            state, "analyst", "neighbors", {"label": "Customer", "key": "1", "hops": 3}
        )
        assert (
            rows
            == in_mcp
            == [
                {"hops": 1, "label": "Order", "key": "10", "relationship": "PLACED_BY"},
                {"hops": 2, "label": "Product", "key": "7", "relationship": "OF_PRODUCT"},
                {"hops": 3, "label": "Order", "key": "11", "relationship": "OF_PRODUCT"},
            ]
        )

    async def test_one_hop_by_default(self, state, cypher):
        rows = await _sql("SELECT * FROM provisa.neighbors('Product', '7')", "analyst", state)
        assert rows == [
            {"hops": 1, "label": "Order", "key": "10", "relationship": "OF_PRODUCT"},
            {"hops": 1, "label": "Order", "key": "11", "relationship": "OF_PRODUCT"},
        ]

    async def test_the_direction_and_relationships_bound_the_walk(self, state, cypher):
        # PLACED_BY runs order -> customer: out of a customer it reaches nothing.
        out = await _sql(
            "SELECT * FROM provisa.neighbors('Customer', '1', 'PLACED_BY', 'out', 2)",
            "analyst",
            state,
        )
        into = await _sql(
            "SELECT * FROM provisa.neighbors('Customer', '1', 'PLACED_BY', 'in', 2)",
            "analyst",
            state,
        )
        assert out == []
        assert into == [{"hops": 1, "label": "Order", "key": "10", "relationship": "PLACED_BY"}]


class TestPaths:
    async def test_every_path_within_the_bound_one_row_per_step(self, state, cypher):
        rows = await _sql(
            "SELECT * FROM provisa.paths('Product', '7', 'Product', '8', 4)", "analyst", state
        )
        in_mcp = await tool_commands.call(
            state,
            "analyst",
            "paths",
            {
                "start_label": "Product",
                "start_key": "7",
                "end_label": "Product",
                "end_key": "8",
                "max_hops": 4,
            },
        )
        assert (
            rows
            == in_mcp
            == [
                _step(1, 0, "Product", "7", None),
                _step(1, 1, "Order", "11", "OF_PRODUCT"),
                _step(1, 2, "Customer", "2", "PLACED_BY"),
                _step(1, 3, "Order", "12", "PLACED_BY"),
                _step(1, 4, "Product", "8", "OF_PRODUCT"),
            ]
        )

    async def test_a_path_longer_than_max_hops_is_left_out(self, state, cypher):
        rows = await _sql(
            "SELECT * FROM provisa.paths('Product', '7', 'Product', '8', 3)", "analyst", state
        )
        assert rows == []

    async def test_max_hops_is_required(self, state, cypher):
        with pytest.raises(Exception, match="max_hops"):
            await _sql(
                "SELECT * FROM provisa.paths('Product', '7', 'Product', '8')", "analyst", state
            )


_STEP_COLUMNS = [
    ("path", "integer"),
    ("step", "integer"),
    ("label", "text"),
    ("key", "text"),
    ("relationship", "text"),
]
_NEIGHBOR_COLUMNS = [
    ("hops", "integer"),
    ("label", "text"),
    ("key", "text"),
    ("relationship", "text"),
]


class TestAWalkThatReachesNothingStillDescribesItsColumns:
    """Zero rows hold no names to read: the columns are the command's declared ones (REQ-1159), in
    the answer and where a client describes the call before it runs."""

    @pytest.mark.parametrize(
        ("call", "columns"),
        [
            ("shortest_path('Customer', '1', 'Product', '7')", _STEP_COLUMNS),
            ("paths('Customer', '1', 'Product', '7', 4)", _STEP_COLUMNS),
            ("neighbors('Customer', '1')", _NEIGHBOR_COLUMNS),
        ],
    )
    async def test_the_answer_and_its_description_name_them(self, state, cypher, call, columns):
        from provisa.pgwire._pipeline import _function_call_shape
        from provisa.pgwire.function_call import maybe_invoke_registered_function

        # Customer and product are joined only through orders, which this caller cannot read.
        result = await maybe_invoke_registered_function(
            ClientStatement(f"SELECT * FROM provisa.{call}"), "no_orders", state
        )
        assert result is not None and result.column_types is not None
        assert result.rows == []
        assert list(zip(result.column_names, result.column_types, strict=True)) == columns
        assert _function_call_shape(f"provisa.{call.split('(')[0]}", state) == columns


class TestFlightSqlAnswersTheDeclaredColumns:
    """REQ-2175: the schema a Flight SQL client is told before a call is the one its rows arrive
    with, whether the walk reaches anything or not: each column is its declared type (REQ-1159),
    never one read off the values at hand (none at all, for a walk that reaches nothing)."""

    @pytest.mark.parametrize("role", ["analyst", "no_orders"])
    @pytest.mark.parametrize(
        ("call", "columns"),
        [
            ("shortest_path('Customer', '1', 'Product', '7')", _STEP_COLUMNS),
            ("paths('Customer', '1', 'Product', '7', 4)", _STEP_COLUMNS),
            ("neighbors('Customer', '1')", _NEIGHBOR_COLUMNS),
        ],
    )
    def test_with_rows_or_none(self, state, cypher, monkeypatch, role, call, columns):
        import asyncio

        from provisa.api.flight.flightsql import described_schema
        from provisa.api.flight.server import ProvisaFlightServer

        server = ProvisaFlightServer.__new__(ProvisaFlightServer)  # __init__ opens a listener
        server._state = state
        monkeypatch.setattr(server, "_run_on_loop", lambda coro: asyncio.run(coro))
        monkeypatch.setattr(server, "_license_stream", lambda table, _role: table)
        table = server._do_get_sql_governed(
            {"query": f"SELECT * FROM provisa.{call}", "role": role}
        )
        assert (table.num_rows > 0) == (role == "analyst")
        assert table.schema == described_schema(columns)


async def test_a_call_is_described_before_its_arguments_are_bound(state, monkeypatch):
    """REQ-589, REQ-2175: a prepared call's columns are the command's, whatever is bound to its
    ``$N`` arguments afterwards."""
    from provisa.api import app
    from provisa.pgwire._pipeline import describe_pgwire_statement

    monkeypatch.setattr(app, "state", state)
    described = await describe_pgwire_statement(
        ClientStatement("SELECT * FROM provisa.shortest_path($1, $2, $3, $4)"), "analyst"
    )
    assert described.shape == _STEP_COLUMNS


class TestBindings:
    @pytest.mark.parametrize("name", _WALKS)
    def test_bound_on_every_surface_but_cypher(self, name):
        from provisa.core.builtin_commands import shipped
        from provisa.core.command_bindings import binding_name

        fn = shipped(name)
        assert fn is not None and fn["system"] and fn["kind"] == "query"
        assert binding_name(fn, "sql") == name
        assert binding_name(fn, "rest") == name
        assert binding_name(fn, "sparql") == name
        assert binding_name(fn, "graphql") == "provisa_" + name.removeprefix("provisa.")
        assert binding_name(fn, "cypher") is None
        # its MCP face is the tool of the same name
        assert binding_name(fn, "mcp") is None
        assert tool_commands.COMMAND_OF[name.removeprefix("provisa.")] == name

    @pytest.mark.parametrize("name", _WALKS)
    async def test_a_cypher_call_is_refused_by_name(self, state, cypher, name):
        from provisa.api.data.action_exec import run_cypher_call
        from provisa.cypher.command_call import parse_command_call

        call = parse_command_call(f"CALL {name}('Customer', '1', 'Product', '7', 2)", {})
        assert call is not None
        with pytest.raises(ApiError) as refused:
            await run_cypher_call(call, state, "analyst")
        assert refused.value.code == "functions.unknown_command"
        assert repr(name) in refused.value.detail
        assert cypher.sent == []
