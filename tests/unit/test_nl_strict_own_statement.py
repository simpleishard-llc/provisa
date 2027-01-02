# Copyright (c) 2026 Kenneth Stott
# Canary: 0d4b7f2e-8c31-4a65-b9d2-7e5f1a3c6b48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Strict NL's SQL is a statement Provisa wrote: the governed statement compiled from the GraphQL
it judged, its tables read through their governed relations under ``_provisa_source``. It is run
as Provisa's own (REQ-266), its rows the SQL branch's answer under the role's row rule, never
refused V008 as a client's text of the same words is (REQ-603)."""

# Requirements: REQ-266, REQ-357, REQ-603

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
from graphql import build_schema

import provisa.api.app as app_mod
from provisa.compiler.directives import cache_hint_for, extract_directives_from_sql_comments
from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.nl import executor, runner
from provisa.pgwire import _pipeline
from tests.unit import test_governed_relation_source_name as source
from tests.unit.test_own_statements import _duckdb_rows

_READ = "SELECT t.id FROM s.trips t"


@pytest.fixture
def served(monkeypatch):
    """The state with ``s.trips``, the analyst's row rule ``id = 2`` on it; the pipeline's entry
    governs for real and its terminal answers the statement's rows from DuckDB."""
    monkeypatch.setattr(app_mod, "state", source._served("id = 2", None), raising=False)
    entered: list[dict] = []

    async def _govern(sql, role_id, **given):
        entered.append({"sql": sql, **given})
        for key in ("params", "approved", "deliver", "buffered", "serve_cached", "may_create"):
            given.pop(key, None)
        governed = await _pipeline.govern_statement(sql, role_id, **given)
        return SimpleNamespace(tree=governed.tree, ctx=governed.ctx, result_shape=None)

    async def _execute(governed, *_state):
        physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
        return SimpleNamespace(
            rows=_duckdb_rows(physical), column_names=["id"], redirect=None, result_shape=None
        )

    async def _no_command(*_args):
        return None

    monkeypatch.setattr(_pipeline, "_govern_and_route", _govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", _execute)
    monkeypatch.setattr(
        "provisa.pgwire.function_call.maybe_invoke_registered_function", _no_command
    )
    monkeypatch.setattr("provisa.executor.money_typing.money_rows", _plain_rows)
    return entered


async def _plain_rows(result, _shape):
    return [dict(zip(result.column_names, row, strict=True)) for row in result.rows]


async def _governed_tree():
    governed = await _pipeline.govern_statement(_READ, "analyst")
    assert SOURCE_NAME in governed.tree.sql(dialect="postgres")
    return governed.tree


@pytest.mark.asyncio
async def test_the_governed_statement_is_answered_as_provisas_own(served):
    tree = await _governed_tree()
    answer = await executor.execute_own_sql(
        tree, "analyst", app_mod.state, shown=tree.sql(dialect="postgres"), deliver=None
    )
    assert answer == {"columns": ["id"], "rows": [{"id": 2}]}
    # Its rows are an answer: buffered and served as the raw-SQL chokepoint serves one.
    given = served[-1]
    assert {k: given[k] for k in ("deliver", "buffered", "serve_cached")} == {
        "deliver": None,
        "buffered": True,
        "serve_cached": True,
    }
    assert "params" not in given  # the statement holds no bound values


@pytest.mark.asyncio
async def test_its_text_sent_as_a_clients_is_refused(served):
    text = (await _governed_tree()).sql(dialect="postgres")
    with pytest.raises(GovernanceRefused) as refused:
        await executor.execute(text, "sql", "analyst", app_mod.state, deliver=None)
    assert [v.code for v in refused.value.violations] == ["V008"]


@pytest.mark.asyncio
async def test_a_forced_delivery_is_the_answer(served, monkeypatch):
    handle = {"redirect_url": "http://results/x"}

    async def _delivered(governed, *_state):
        return SimpleNamespace(rows=[], column_names=["id"], redirect=handle, result_shape=None)

    monkeypatch.setattr(_pipeline, "_execute_plan", _delivered)
    tree = await _governed_tree()
    forced = object()
    answer = await executor.execute_own_sql(
        tree,
        "analyst",
        app_mod.state,
        shown=tree.sql(dialect="postgres"),
        deliver=forced,  # type: ignore[arg-type]
    )
    assert answer == {"redirect": handle}
    assert served[-1]["deliver"] is forced


_HINTS = "-- @provisa route=direct\n-- @provisa cache_ttl=30\n"


@pytest.mark.asyncio
async def test_the_hints_it_was_shown_with_are_read_as_the_sql_branch_reads_them(served):
    """The SQL the panel shows carries the request's hints as ``-- @provisa`` lines ahead of the
    statement; run as Provisa's own, its tree is run with those hints, read as a client's text of
    the same words reads them: its route hint (REQ-030), its cache opt-in (REQ-544)."""
    tree = await _governed_tree()
    shown = _HINTS + "-- provisa-params: $1=2\n" + tree.sql(dialect="postgres")
    await executor.execute_own_sql(tree, "analyst", app_mod.state, shown=shown, deliver=None)
    ran = served[-1]["sql"]
    assert extract_directives_from_sql_comments(ran) == extract_directives_from_sql_comments(shown)
    assert extract_directives_from_sql_comments(ran).steward_hint == "direct"
    assert cache_hint_for("sql", ran) == cache_hint_for("sql", shown)
    # The values it binds are the tree's own (params_of), never read again from the text shown.
    assert "provisa-params" not in ran and "params" not in served[-1]


@pytest.mark.asyncio
async def test_a_statement_shown_without_hints_runs_with_none(served):
    tree = await _governed_tree()
    await executor.execute_own_sql(
        tree, "analyst", app_mod.state, shown=tree.sql(dialect="postgres"), deliver=None
    )
    assert served[-1]["sql"] == tree.sql(dialect="postgres")


_SDL = "type Query { persons: [Person] }\ntype Person { id: ID! }"
_QUERY = "query Q { persons { id } }"


@pytest.mark.asyncio
async def test_the_strict_chain_checks_its_sql_as_the_compiled_tree(monkeypatch):
    tree = sqlglot.parse_one(f"SELECT {SOURCE_NAME}.id FROM s.trips {SOURCE_NAME}", read="postgres")
    checked: list[tuple] = []

    async def _compile_query(role, query, variables):
        return [{"semantic_sql": "shown text", "semantic_tree": tree, "compiled_cypher": None}]

    async def _loop(nl_query, target, schema_sdl, compiler, llm, relevant_entities="", paths=""):
        result = await compiler(_QUERY)
        return (_QUERY, None) if result.valid else (None, result.error)

    async def _llm_ctx(app_state):
        return None, {}

    async def _check(target, statement, own):
        checked.append((target, statement, own))
        return None

    monkeypatch.setattr("provisa.api.admin.dev_queries.compile_query", _compile_query)
    monkeypatch.setattr(runner, "generation_loop", _loop)
    monkeypatch.setattr(runner, "_resolve_llm_org_ctx", _llm_ctx)
    monkeypatch.setattr("provisa.llm.client.ProvisaLLMClient", lambda *a, **k: object())
    state = SimpleNamespace(schemas={"analyst": build_schema(_SDL)})
    _graphql, sql, _cypher, error = await runner._generate_graphql_sql_from_nl(
        "who?",
        "analyst",
        state,
        check=_check,  # type: ignore[arg-type]
    )
    assert error is None and sql == "shown text"
    assert checked == [("graphql", _QUERY, None), ("sql", "shown text", tree)]
