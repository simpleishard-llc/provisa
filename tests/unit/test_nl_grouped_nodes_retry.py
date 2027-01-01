# Copyright (c) 2026 Kenneth Stott
# Canary: 9d4e2a71-3c58-4b0f-a6e2-71f8c5d03b94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The strict Ask your data loop over a model that writes the shape its prompt teaches: a
_group_by root with a relationship under nodes (``nodes { customer { name } }``). Its compiled
statement aggregates each group's rows as ``COALESCE(JSON_AGG(...), '[]')``; the loop's check
refused that as a raw column, so the model, repeating the shape on every retry, ran out of
attempts and the question answered Not available on SQL, GraphQL and Cypher. It is accepted on
the first attempt. A compiled statement the check does refuse is told back in GraphQL terms:
the root field to rewrite, then the SQL check's own words."""

# Requirements: REQ-355, REQ-464, REQ-654

from types import SimpleNamespace

import pytest
import sqlglot
from graphql import parse

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.nl import runner
from provisa.nl.declined import CannotAnswer
from tests.unit.test_group_by import _build_schema_and_ctx_with_rel

_RECORDED = (
    "query OrdersByRegion {\n"
    "  orders_group_by(by: [region]) {\n"
    "    groupKey\n"
    "    aggregate { count }\n"
    "    nodes { id customer { name } }\n"
    "  }\n"
    "}"
)


class _Recorded:
    """A model that answers every prompt with the same recorded generation."""

    def __init__(self, generation: str) -> None:
        self.generation = generation
        self.prompts: list[str] = []

    async def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.generation


async def _ask(monkeypatch, generation: str, semantic_tree=None, asked=None):
    """``asked``: where the model is put, for a question that ends in no answer."""
    schema, ctx = _build_schema_and_ctx_with_rel()
    model = _Recorded(generation)
    if asked is not None:
        asked.append(model)

    async def _compile_query(role, query, variables):
        [compiled] = compile_query(parse(query), ctx)
        tree = semantic_tree or make_semantic_sql(compiled.statement_tree.copy(), ctx)
        return [
            {
                "semantic_sql": tree.sql(dialect="postgres"),
                "semantic_tree": tree,
                "compiled_cypher": None,
            }
        ]

    async def _llm_ctx(app_state):
        return None, {}

    monkeypatch.setattr("provisa.api.admin.dev_queries.compile_query", _compile_query)
    monkeypatch.setattr(runner, "_resolve_llm_org_ctx", _llm_ctx)
    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", lambda *a, **k: model)
    state = SimpleNamespace(schemas={"analyst": schema})
    answer = await runner._generate_graphql_sql_from_nl(
        "how many orders are there by region, with each order's customer?",
        "analyst",
        state,  # type: ignore[arg-type]
    )
    return answer, model


@pytest.mark.asyncio
async def test_a_group_by_with_a_relationship_in_nodes_is_answered_first_time(monkeypatch):
    (graphql, sql, _cypher, error), model = await _ask(monkeypatch, _RECORDED)
    assert error is None
    assert graphql == _RECORDED
    assert sql is not None and "JSON_AGG" in sql.upper() and "GROUP BY" in sql.upper()
    assert len(model.prompts) == 1


@pytest.mark.asyncio
async def test_a_refused_compiled_statement_is_told_back_in_graphql_terms(monkeypatch):
    refused = sqlglot.parse_one(
        "SELECT region, status, COUNT(*) FROM orders GROUP BY region", read="postgres"
    )
    asked: list[_Recorded] = []
    with pytest.raises(CannotAnswer) as said_no:
        await _ask(monkeypatch, _RECORDED, refused, asked)
    (model,), error = asked, said_no.value.reason
    # Each retry was given the GraphQL to change, not only SQL the model never wrote.
    retry = model.prompts[1]
    for said in (error, retry):
        assert "GraphQL root field orders_group_by" in said
        assert "by: [...]" in said
        assert "GROUP BY error" in said and "'status'" in said
