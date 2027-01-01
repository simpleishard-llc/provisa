# Copyright (c) 2026 Kenneth Stott
# Canary: 48524d2f-51fb-4c58-9c05-a2bd83dd17ed
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the strict NL loop checks GROUP BY on the compiled semantic tree that
dev_queries.compile_query carries, never on a parse of its rendered semantic_sql."""

# Requirements: REQ-913, REQ-464

from types import SimpleNamespace

import pytest
import sqlglot
from graphql import build_schema

from provisa.nl import runner
from provisa.nl.declined import CannotAnswer
from provisa.nl.loop import CompileResult, check_sql_tree

_SDL = "type Query { persons: [Person] }\ntype Person { id: ID! }"
_QUERY = "query Q { persons { id } }"
# Text no SQL parser reads: a check of the rendered form could not pass it.
_UNREADABLE_TEXT = "this is not sql ((("


def _tree(sql: str):
    return sqlglot.parse_one(sql, read="postgres")


async def _strict(monkeypatch, semantic_tree) -> tuple:
    async def _compile_query(role, query, variables):
        return [
            {
                "semantic_sql": _UNREADABLE_TEXT,
                "semantic_tree": semantic_tree,
                "compiled_cypher": None,
            }
        ]

    async def _loop(
        nl_query, target, schema_sdl, compiler, llm, relevant_entities="", paths="", **_k
    ):
        result = await compiler(_QUERY)
        return (_QUERY, None) if result.valid else (None, result.error)

    async def _llm_ctx(app_state):
        return None, {}

    monkeypatch.setattr("provisa.api.admin.dev_queries.compile_query", _compile_query)
    monkeypatch.setattr(runner, "generation_loop", _loop)
    monkeypatch.setattr(runner, "_resolve_llm_org_ctx", _llm_ctx)
    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", lambda *a, **k: object())
    state = SimpleNamespace(schemas={"analyst": build_schema(_SDL)})
    return await runner._generate_graphql_sql_from_nl("who?", "analyst", state)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_strict_loop_checks_the_semantic_tree_not_its_text(monkeypatch):
    tree = _tree("SELECT region, COUNT(*) AS n FROM orders GROUP BY region")
    graphql, sql, _cypher, error = await _strict(monkeypatch, tree)
    assert error is None
    assert graphql == _QUERY
    assert sql == _UNREADABLE_TEXT  # the panel is still shown the rendered semantic_sql


@pytest.mark.asyncio
async def test_strict_loop_refuses_a_group_by_error_in_the_tree(monkeypatch):
    tree = _tree("SELECT region, status, COUNT(*) AS n FROM orders GROUP BY region")
    with pytest.raises(CannotAnswer) as said:  # no GraphQL that compiles: not expressed by it
        await _strict(monkeypatch, tree)
    assert said.value.obstacle == "LANGUAGE"
    assert "GROUP BY error" in said.value.reason and "status" in said.value.reason


def test_check_sql_tree_reads_a_tree():
    assert check_sql_tree(_tree("SELECT a, SUM(b) FROM t GROUP BY a")) == CompileResult(valid=True)
    bad = check_sql_tree(_tree("SELECT json_agg(DISTINCT a) FROM t"))
    assert not bad.valid
