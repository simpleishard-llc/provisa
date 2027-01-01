# Copyright (c) 2026 Kenneth Stott
# Canary: 70cd0154-c129-464d-bd3a-3c9eedfc0557
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every statement Provisa writes from a GraphQL query converts back to that query (REQ-2377,
amended 2026-12-26): a query compiled to the semantic SQL the GraphQL page opens in SQL, shaped
and plain, converts to GraphQL that compiles to that same statement, and is that query.

The queries are the shapes the GraphQL compiler's tests compile, on the demo's tables
(test_sql_to_api ``_joined_model``): a root field's where, order and page; a to-one and a list
relationship field, nested, aliased and placed among the columns; a list's where, order_by,
limit, offset and distinct_on; a junction-backed list; a relationship's condition in a where."""

# Requirements: REQ-2377

from __future__ import annotations

import pytest
from graphql import parse

from provisa.compiler import naming as _naming
from provisa.compiler.sql_to_api import _ungrouped, parse_statement
from tests.unit.test_sql_to_api import _converted, _joined_model, _shown

_QUERIES = [
    # A root field's own arguments.
    "{ assignments { id status } }",
    '{ assignments(where: {status: {eq: "open"}}) { id } }',
    "{ assignments(where: {id: {gte: 10, lt: 16}}) { id } }",
    '{ assignments(where: {_or: [{status: {eq: "open"}}, {status: {is_null: true}}]}) { id } }',
    '{ assignments(where: {_not: {status: {eq: "done"}}}) { id } }',
    '{ assignments(where: {status: {in: ["open", "done"]}}) { id } }',
    '{ assignments(where: {status: {like: "o%"}}) { id } }',
    '{ assignments(where: {status: {ilike: "O%"}}) { id } }',
    "{ assignments(order_by: [{status: desc}, {id: asc}], limit: 3, offset: 1) { id status } }",
    "{ assignments(order_by: [{status: asc_nulls_first}]) { id } }",
    "{ assignments(limit: 25) { s: status id } }",
    # The maintainer's query (2026-12-26), on the demo's tables.
    "{ assignments(limit: 25) { id employee_id breed_name status breed { species name } } }",
    # To-one relationship fields.
    "{ assignments { id employee { name dept } } }",
    "{ assignments { b: breed { s: species name } id } }",
    "{ assignments(order_by: [{id: desc}]) { breed { name } status employee { name } } }",
    "{ pets { name parent { name parent { name } } } }",
    # Lists.
    "{ breeds { name assignments { id status } } }",
    "{ breeds { name assignments { id employee { name } } } }",
    '{ breeds { name assignments(where: {status: {eq: "open"}}) { id } } }',
    "{ breeds { name assignments(order_by: [{id: desc}]) { id } } }",
    "{ breeds { name assignments(limit: 2) { id } } }",
    "{ breeds { name assignments(order_by: [{id: desc}], limit: 2, offset: 1) { id } } }",
    "{ breeds { name assignments(offset: 0) { id } } }",
    '{ breeds { name assignments(where: {status: {eq: "open"}}, order_by: [{id: desc}], limit: 2) '
    "{ id status } } }",
    "{ breeds { name pets(distinct_on: [breed_name], order_by: [{breed_name: asc}, {id: desc}]) "
    "{ id } } }",
    "{ breeds { b: name open: assignments { id } pets { name } } }",
    '{ breeds(where: {species: {eq: "cat"}}, order_by: [{name: desc}], limit: 5, offset: 1) '
    "{ name assignments(order_by: [{id: desc}], limit: 2, offset: 1) { id employee { name } } } }",
    "{ breeds { name pets { name parent { name } } } }",
    # A junction-backed list.
    "{ pets { name checked_by { name } } }",
    "{ pets { name checked_by(order_by: [{name: asc}], limit: 1) { name } } }",
    # A relationship's condition.
    '{ breeds(where: {assignments: {status: {eq: "open"}}}) { name } }',
    '{ breeds(where: {_not: {pets: {name: {eq: "Rex"}}}}) { name } }',
    '{ assignments(where: {breed: {species: {eq: "cat"}}}) { id breed { name } } }',
    "{ assignments(where: {breed: {}}) { id } }",
    '{ breeds { name assignments(where: {employee: {name: {eq: "Ann"}}}) { id } } }',
]


@pytest.fixture(scope="module")
def demo():
    return _joined_model()


@pytest.fixture(autouse=True)
def _snake_case():
    _naming.configure(gql="snake")


def _statement(model, text: str, *, flat: bool):
    """The statement ``text`` compiles to, its values in their places, as the converter reads it."""
    return parse_statement(_shown(model, text, flat=flat))


@pytest.mark.parametrize("flat", [False, True], ids=["shaped", "plain"])
@pytest.mark.parametrize("query", _QUERIES)
def test_the_statement_of_a_query_converts_back_to_it(demo, query, flat):
    sql = _shown(demo, query, flat=flat)
    out = _converted(demo, sql)
    graphql = out["graphql"]
    assert graphql.query is not None, (graphql.clause, graphql.reason, sql)
    # The same query: what it compiles to is the statement it was read from ...
    again = _statement(demo, graphql.query, flat=flat)
    assert _ungrouped(again) == _ungrouped(parse_statement(sql)), graphql.query
    # ... and it reads each field the query reads, under the name the query answers it by.
    assert _fields(graphql.query) == _fields(query)


def _fields(text: str) -> list[str]:
    """The fields ``text`` selects, each by its path of answer names, in order."""
    out: list[str] = []

    def walk(selection, above: str) -> None:
        for node in selection.selections:
            key = node.alias.value if node.alias else node.name.value
            path = f"{above}.{key}" if above else key
            out.append(f"{path}={node.name.value}")
            if node.selection_set is not None:
                walk(node.selection_set, path)

    (operation,) = parse(text).definitions
    walk(operation.selection_set, "")
    return out
