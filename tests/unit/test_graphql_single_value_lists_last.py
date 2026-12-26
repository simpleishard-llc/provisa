# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0b7f0e-0c1f-4f5c-9a57-3a0b6f1d7c24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single value given for a list is the list of it, GraphQL's input coercion (REQ-2398), in a
command's order_by, a similar search's vector, a subgraph's representations, an array parameter
and a group-by's distinct_on -- written in the query or sent as a variable. And a group-by's
distinct_on keeps one group of each distinct value, the first in its order (REQ-654, REQ-213)."""

# Requirements: REQ-2398, REQ-360, REQ-430, REQ-259, REQ-1986, REQ-654, REQ-213

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from graphql import parse, print_ast, validate

from provisa.api.data import mutations
from provisa.compiler.sql_gen import compile_query
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.json_encoder.rows import serialize_rows
from tests.unit.test_aggregate_parameters import _array_schema
from tests.unit.test_federation_entities import _read, fed  # noqa: F401 -- a fixture
from tests.unit.test_group_by import _build_schema_and_ctx
from tests.unit.test_vector_similarity_graphql import _schema as _docs_schema


def _compiled(model: tuple[Any, Any], query: str, variables: dict | None = None) -> Any:  # noqa: ANN401
    schema, ctx = model
    document = parse(query)
    assert not validate(schema, document), validate(schema, document)
    (compiled,) = compile_query(document, ctx, variables)
    return compiled


# --- a command's order_by ---

#: "i" and "d" are letters of "id": read letter by letter, they order the rows otherwise.
_COMMAND_ROWS = [
    {"id": 2, "i": 1, "d": 3},
    {"id": 1, "i": 2, "d": 2},
    {"id": 3, "i": 3, "d": 1},
]


async def _command(monkeypatch, query: str, variables: dict | None = None) -> list[int]:
    async def rows(*_args: Any, capped: bool = True) -> list[dict]:
        return _COMMAND_ROWS

    async def as_they_are(given: list[dict], *_args: Any) -> list[dict]:
        return given

    monkeypatch.setattr(mutations, "invoke_tracked_function", rows)
    monkeypatch.setattr(mutations, "bind_named_args", lambda *_args: {})
    monkeypatch.setattr(mutations, "_maybe_resolve_relationships", as_they_are)
    state = SimpleNamespace(
        tracked_functions={"refunds": {"returns": ""}},
        tracked_webhooks={},
        roles={"reader": {"id": "reader", "capabilities": ["full_results"]}},
    )
    (field,) = parse(query).definitions[0].selection_set.selections  # pyright: ignore[reportAttributeAccessIssue]
    got = await mutations._execute_action_field(
        "refunds", field, state, variables, role_id="reader"
    )
    return [r["id"] for r in got]


@pytest.mark.asyncio
@pytest.mark.parametrize(("order", "ids"), [("id", [1, 2, 3]), ("id desc", [3, 2, 1])])
async def test_a_commands_order_by_of_one_column_is_the_list_of_it(monkeypatch, order, ids):
    assert await _command(monkeypatch, f'{{ refunds(order_by: ["{order}"]) {{ id }} }}') == ids
    assert await _command(monkeypatch, f'{{ refunds(order_by: "{order}") {{ id }} }}') == ids
    asked = "query($o: [String!]) { refunds(order_by: $o) { id } }"
    assert await _command(monkeypatch, asked, {"o": order}) == ids


# --- a similar search's vector ---


def _most_like(compiled: Any) -> list[int]:  # noqa: ANN401 -- a CompiledQuery
    con = duckdb.connect()
    con.execute("CREATE SCHEMA public")
    con.execute("CREATE TABLE public.docs (id INTEGER, title VARCHAR, vec DOUBLE[])")
    con.execute("INSERT INTO public.docs VALUES (1, 'against', [-3.0]), (2, 'along', [2.0])")
    con.execute("CREATE MACRO cosine_similarity(a, b) AS list_cosine_similarity(a, b)")
    return [r[0] for r in con.execute(compiled.sql, compiled.params).fetchall()]


def test_a_searchs_vector_of_one_number_is_the_list_of_it():
    model = _docs_schema()("admin")
    listed = _compiled(model, "{ docs(similar: {column: vec, vector: [0.5]}) { id } }")
    assert (listed.params, _most_like(listed)) == ([[0.5]], [2, 1])
    asked = "query($v: [Float!]) { docs(similar: {column: vec, vector: $v}) { id } }"
    for single in (
        _compiled(model, "{ docs(similar: {column: vec, vector: 0.5}) { id } }"),
        _compiled(model, asked, {"v": 0.5}),
    ):
        assert (single.sql, single.params) == (listed.sql, listed.params)
        assert _most_like(single) == [2, 1]


# --- a subgraph's representations ---


def test_one_representation_is_the_list_of_it(fed):  # noqa: F811
    fields = "{ __typename ... on Orders { amount } }"
    written = '{__typename: "Orders", id: 1}'
    asked = f"query ($r: [_Any!]!) {{ _entities(representations: $r) {fields} }}"
    reads = [
        _read(fed, f"{{ _entities(representations: [{written}]) {fields} }}"),
        _read(fed, f"{{ _entities(representations: {written}) {fields} }}"),
        _read(fed, asked, {"r": {"__typename": "Orders", "id": 1}}),
    ]
    for read in reads:
        assert "orders(where: {id: {in: $e0_id}}, limit: 1)" in print_ast(read.document)
        assert read.variables == {"e0_id": [1]}
        assert read.answer({"data": {"e0": [{"id": 1, "amount": 5}]}}) == {
            "data": {"_entities": [{"__typename": "Orders", "id": 1, "amount": 5}]}
        }


# --- an array parameter ---


@pytest.mark.parametrize("required", [True, False])
def test_an_array_parameter_of_one_element_is_the_list_of_it(required):
    model = _array_schema(required)
    listed = _compiled(model, "{ similarMovies(query_vector: [0.5]) { id } }")
    assert "\"_nf_query_vector\" = '[0.5]'" in listed.sql
    assert listed.api_args == {"query_vector": [0.5]}
    mark = "!" if required else ""
    asked = f"query($q: [Float!]{mark}) {{ similarMovies(query_vector: $q) {{ id }} }}"
    for single in (
        _compiled(model, "{ similarMovies(query_vector: 0.5) { id } }"),
        _compiled(model, asked, {"q": 0.5}),
    ):
        assert (single.sql, single.api_args) == (listed.sql, listed.api_args)


def test_an_array_parameter_of_one_element_is_listed_under_an_aggregate():
    model = _array_schema(False, enable_aggregates=True)
    field = next(n for n in model[0].query_type.fields if n.lower().endswith("aggregate"))
    ask = "{{ {}(query_vector: {}) {{ aggregate {{ count }} }} }}"
    listed = _compiled(model, ask.format(field, "[0.5]"))
    assert listed.api_args == {"query_vector": [0.5]}
    single = _compiled(model, ask.format(field, "0.5"))
    assert (single.sql, single.api_args) == (listed.sql, listed.api_args)


# --- a group-by's distinct_on ---

#: Groups by (region, status): eu new 1, eu done 2, us new 3, us done 1, ap new 1.
_ORDERS = [
    (1, 5, "eu", "new"),
    (2, 1, "eu", "done"),
    (3, 1, "eu", "done"),
    (4, 2, "us", "new"),
    (5, 2, "us", "new"),
    (6, 2, "us", "new"),
    (7, 9, "us", "done"),
    (8, 4, "ap", "new"),
]


@pytest.fixture
def orders():
    return _build_schema_and_ctx()


@pytest.fixture(params=["duckdb", "postgres"])
def answer(request, orders):
    """Each group of a group-by as the engine's rows answer it."""
    create = (
        "CREATE SCHEMA {0}; CREATE TABLE {0}.orders (id INTEGER, amount DECIMAL(10,2), "
        "region VARCHAR, status VARCHAR, created_at TIMESTAMP)"
    )
    insert = "INSERT INTO {0}.orders VALUES " + ", ".join(
        f"({i}, {a}, '{r}', '{s}', NULL)" for i, a, r, s in _ORDERS
    )

    def groups(run, query: str, variables: dict | None) -> list[dict]:
        compiled = _compiled(orders, query, variables)
        rows = run(compiled)
        return serialize_rows(rows, compiled.columns, compiled.root_field)["data"][
            "orders_group_by"
        ]

    if request.param == "duckdb":
        con = duckdb.connect()
        con.execute(create.format("public"))
        con.execute(insert.format("public"))

        def run(compiled):
            return con.execute(
                transpile_to_duckdb(compiled.sql, generated=True), compiled.params
            ).fetchall()

        yield lambda query, variables=None: groups(run, query, variables)
        con.close()
        return
    import psycopg

    dsn = request.getfixturevalue("embedded_postgres").dsn()
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS distinct_groups CASCADE")
        for statement in create.format("distinct_groups").split("; "):
            conn.execute(statement)  # pyright: ignore[reportArgumentType, reportCallIssue]
        conn.execute(insert.format("distinct_groups"))  # pyright: ignore[reportArgumentType, reportCallIssue]
        cursor = psycopg.RawCursor(conn)

        def run_pg(compiled):
            sql = compiled.sql.replace('"public".', '"distinct_groups".')
            return cursor.execute(sql, compiled.params).fetchall()

        yield lambda query, variables=None: groups(run_pg, query, variables)
        conn.execute("DROP SCHEMA distinct_groups CASCADE")


def _keys(groups: list[dict]) -> list[tuple]:
    return [(*g["groupKey"].values(), g["aggregate"]["count"]) for g in groups]


_MOST_FIRST = "order_by: [{groupKey: {region: asc}}, {aggregate: {count: desc}}]"
_FEWEST_FIRST = "order_by: [{groupKey: {region: desc}}, {aggregate: {count: asc}}]"
_ASK = "{{ orders_group_by(by: [region, status], {}) {{ groupKey aggregate {{ count }} }} }}"


@pytest.mark.parametrize("given", ["[region]", "region"])
@pytest.mark.parametrize(
    ("rest", "kept"),
    [
        (_MOST_FIRST, [("ap", "new", 1), ("eu", "done", 2), ("us", "new", 3)]),
        (_FEWEST_FIRST, [("us", "done", 1), ("eu", "new", 1), ("ap", "new", 1)]),
        (f"{_MOST_FIRST}, limit: 1, offset: 2", [("us", "new", 3)]),
        (
            f"{_MOST_FIRST}, having: {{count: {{lt: 3}}}}",
            [("ap", "new", 1), ("eu", "done", 2), ("us", "done", 1)],
        ),
        (
            f"{_MOST_FIRST}, where: {{id: {{gt: 2}}}}",
            [("ap", "new", 1), ("eu", "done", 1), ("us", "new", 3)],
        ),
    ],
)
def test_a_group_bys_distinct_on_keeps_the_first_group_of_each_value(answer, given, rest, kept):
    assert _keys(answer(_ASK.format(f"distinct_on: {given}, {rest}"))) == kept


@pytest.mark.parametrize("given", [["region"], "region"])
def test_a_group_bys_distinct_on_is_taken_from_a_variable(answer, given):
    asked = "query($d: [OrdersDistinctOnColumn!]) " + _ASK.format(f"distinct_on: $d, {_MOST_FIRST}")
    kept = [("ap", "new", 1), ("eu", "done", 2), ("us", "new", 3)]
    assert _keys(answer(asked, {"d": given})) == kept


def test_a_group_bys_distinct_on_with_no_order_keeps_one_group_of_each_value(answer):
    got = answer(_ASK.format("distinct_on: [status]"))
    assert [g["groupKey"]["status"] for g in got] == ["done", "new"]


def test_a_distinct_group_keeps_its_aggregates_and_its_rows(answer):
    group, second = answer(
        "{ orders_group_by(by: [region, status], distinct_on: region, limit: 2, order_by: "
        "[{groupKey: {region: desc}}, {aggregate: {sum: {amount: desc}}}]) "
        "{ groupKey aggregate { sum { amount } max { amount id } } nodes { id } } }"
    )
    assert group["groupKey"] == {"region": "us", "status": "done"}
    assert float(group["aggregate"]["sum"]["amount"]) == 9
    assert (float(group["aggregate"]["max"]["amount"]), group["aggregate"]["max"]["id"]) == (9, 7)
    assert group["nodes"] == [{"id": 7}]
    assert second["groupKey"] == {"region": "eu", "status": "new"}
    assert second["nodes"] == [{"id": 1}]


@pytest.mark.parametrize("given", ["null", "[]"])
def test_a_distinct_on_of_no_column_keeps_every_group(answer, given):
    assert len(answer(_ASK.format(f"distinct_on: {given}"))) == 5


def test_a_distinct_on_of_no_group_key_is_refused_by_name(orders):
    with pytest.raises(ValueError, match="distinct_on 'amount' is not a group key"):
        _compiled(orders, _ASK.format("distinct_on: [amount]"))


def test_a_distinct_on_not_leading_the_order_is_refused(orders):
    with pytest.raises(ValueError, match="distinct_on columns must be the first columns"):
        _compiled(
            orders,
            _ASK.format("distinct_on: [region], order_by: [{aggregate: {count: desc}}]"),
        )
