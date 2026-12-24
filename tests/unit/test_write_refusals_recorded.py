# Copyright (c) 2026 Kenneth Stott
# Canary: a4d1f7e8-62b3-4c09-8e5a-0b9c7d3f2164
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each place a write is refused records one denial (REQ-1386), on every path of the pipeline and
at the entries that write past it: a COPY's rows and a GraphQL document's own fields."""

# Requirements: REQ-039, REQ-586, REQ-1157, REQ-1386, REQ-2074

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from provisa.audit.context import audit_identity_scope, bind_request_audit
from provisa.compiler.definitions import NotAvailableHere
from tests.unit.test_approval_hook_every_path import _PATHS, _every_path
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

_READ = "SELECT o.id FROM sales.orders o"
_WRITE = "DELETE FROM sales.orders WHERE id = 1"


@pytest.fixture
def recorded(monkeypatch) -> list[tuple]:
    """Each audit row handed to the writer: its status, statement, tables, role and transport."""
    rows: list[tuple] = []

    async def _write(pending, status, *_args, **_named):
        rows.append((status, pending.query_text, pending.table_ids, pending.role_id))

    monkeypatch.setattr("provisa.audit.pipeline.write_audit", _write)
    return rows


@pytest.fixture
def governed(pipeline, recorded):  # noqa: F811
    """The pipeline over its stand-in state, asked by a person, with no response cache."""
    from provisa.cache.store import NoopCacheStore

    pipeline.state.response_cache_store = NoopCacheStore()
    # its source takes a DELETE: what refuses one is the role's rights
    pipeline.state.tables[0].update(
        write_ops=["delete"], write_returns_rows=True, write_refused_forms=[]
    )
    with audit_identity_scope("ada", "http"):
        yield pipeline


def _refuse(*_args: Any, **_named: Any) -> None:
    raise PermissionError("said so")


async def _refuse_later(*_args: Any, **_named: Any) -> None:
    raise PermissionError("said so")


def _one_denial(recorded: list[tuple]) -> None:
    ((status, statement, table_ids, role),) = recorded
    assert (status, table_ids, role) == (403, [1], "analyst")
    assert "DELETE" in statement and "orders" in statement


@pytest.mark.asyncio
@_every_path
async def test_a_write_its_admission_refuses(governed, recorded, path):
    """The role holds no write right."""
    with pytest.raises(PermissionError, match="'write' right"):
        await _PATHS[path](governed, _WRITE)
    _one_denial(recorded)


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    "step,refuse",
    [
        ("provisa.pgwire._pipeline._reject_view_writes", _refuse),
        ("provisa.pgwire._pipeline._reject_unbound_writes", _refuse_later),
        ("provisa.security.selected_domains.refuse_outside", _refuse),
    ],
    ids=["a view", "the environment", "the selected domains"],
)
async def test_a_write_refused_before_or_after_its_admission(
    governed, recorded, monkeypatch, path, step, refuse
):
    from provisa.compiler import stage2

    # the selection is asked of a statement that was governed
    monkeypatch.setattr(stage2, "govern", lambda tree, *_args, **_named: tree)
    monkeypatch.setattr(step, refuse)
    with pytest.raises(PermissionError, match="said so"):
        await _PATHS[path](governed, _WRITE)
    _one_denial(recorded)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "statement,denials",
    [("DELETE FROM results.public.cache", 1), ("SELECT * FROM results.public.cache", 0)],
    ids=["write", "read"],
)
async def test_a_physical_name_is_refused_before_governance(
    governed, recorded, monkeypatch, statement, denials
):
    """The role's governance is not built for it, so the record names no table."""
    from provisa.pgwire import governed_plan

    monkeypatch.setattr(
        governed_plan, "role_governance", lambda *_a, **_k: pytest.fail("governance was built")
    )
    with pytest.raises(PermissionError, match="physical source names are internal"):
        await _PATHS["raw"](governed, statement)
    assert recorded == [(403, statement, [], "analyst")] * denials


@pytest.mark.asyncio
@_every_path
async def test_a_write_its_route_refuses(governed, recorded, monkeypatch, path):
    from provisa.compiler import stage2

    monkeypatch.setattr(stage2, "govern", lambda tree, *_args, **_named: tree)
    runtime = SimpleNamespace(unbound_sources=frozenset(), env="prod", mutation_handling="direct")
    governed.state._active_runtime = lambda: runtime
    monkeypatch.setattr(governed.mod, "_keyed_write_plan", _refuse_later)
    # Undone before the fixture undoes its own stand-in for the routing, which would outlive it.
    with patch.object(governed.mod, "_optimize_and_route", _refuse_later):
        with pytest.raises(PermissionError, match="said so"):
            await _PATHS[path](governed, _WRITE)
    _one_denial(recorded)


@pytest.mark.asyncio
@_every_path
async def test_a_repeated_write_outside_the_selected_domains(governed, recorded, monkeypatch, path):
    """The selection is asked of each use of a governed statement, kept or governed anew."""
    from provisa.compiler import stage2

    monkeypatch.setattr(stage2, "govern", lambda tree, *_args, **_named: tree)
    runtime = SimpleNamespace(unbound_sources=frozenset(), env="prod", mutation_handling="direct")
    governed.state._active_runtime = lambda: runtime
    governed.state.source_pools = SimpleNamespace(has=lambda _source_id: False)
    await _PATHS[path](governed, _WRITE)
    recorded.clear()
    monkeypatch.setattr("provisa.security.selected_domains.refuse_outside", _refuse)
    with pytest.raises(PermissionError, match="said so"):
        await _PATHS[path](governed, _WRITE)
    _one_denial(recorded)


@pytest.mark.asyncio
@_every_path
async def test_a_write_its_source_cannot_take_is_no_denial(governed, recorded, monkeypatch, path):
    """Refused whatever the role holds: nothing was denied to it."""

    def _cannot(*_args, **_named):
        raise NotAvailableHere("not on this source")

    monkeypatch.setattr("provisa.pgwire._pipeline._reject_view_writes", _cannot)
    with pytest.raises(NotAvailableHere):
        await _PATHS[path](governed, _WRITE)
    assert recorded == []


@pytest.mark.asyncio
@_every_path
async def test_a_statement_of_a_request_that_records_itself_writes_no_row(governed, recorded, path):
    """``/data/graphql`` writes the request's one row, a 403 for a refusal."""
    bind_request_audit()  # in this test's own context
    with pytest.raises(PermissionError):
        await _PATHS[path](governed, _WRITE)
    assert recorded == []


@pytest.mark.asyncio
@_every_path
async def test_a_read_is_no_denial(governed, recorded, path):
    await _PATHS[path](governed, _READ)
    assert [row for row in recorded if row[0] == 403] == []


# --- a COPY's rows -------------------------------------------------------------------------------


@pytest.mark.parametrize("refused_at", [0, 1, 2], ids=["its role", "its columns", "its rows"])
def test_a_refused_bulk_load(monkeypatch, recorded, refused_at):
    from provisa.api import org_runtime, role_surface
    from provisa.compiler import write_admission
    from provisa.core import request_context
    from provisa.pgwire import copy_handler, governed_plan, server
    from provisa.pgwire.copy_handler import CopyHandler
    from provisa.security import rights

    asked: list[tuple] = []

    def _admit(*args: Any) -> None:
        asked.append(args)
        if len(asked) == refused_at:
            _refuse()

    async def _in_org(_session, work):
        return await work

    table = SimpleNamespace(
        table_id=7,
        table_name="orders",
        source_id="src",
        schema_name="public",
        original_table_name=None,
    )
    state = SimpleNamespace(roles={}, surfaces={"r": None}, model_stamp=1)
    monkeypatch.setattr(copy_handler, "state", state)
    monkeypatch.setattr(org_runtime, "sources_of", lambda _state: None)
    # a role with no schema is refused before the table is found
    find = (lambda *_a: (table, ["id"])) if refused_at else _refuse
    monkeypatch.setattr(copy_handler, "_find_table_meta", find)
    monkeypatch.setattr(write_admission, "admit_rows", _admit)
    monkeypatch.setattr(governed_plan, "role_governance", lambda *_a: None)
    monkeypatch.setattr(rights, "require_role", lambda *_a: None)
    monkeypatch.setattr(role_surface, "built_surface", lambda _s: None)
    monkeypatch.setattr(request_context, "session_vars_for", lambda _r: None)
    monkeypatch.setattr(CopyHandler, "_approved", lambda self, *a: None)
    monkeypatch.setattr(CopyHandler, "_send_copy_in_response", lambda self, fmt: None)
    monkeypatch.setattr(CopyHandler, "_read_copy_in", lambda self: b"1\n")
    monkeypatch.setattr(server, "_run_with_org", _in_org)
    monkeypatch.setattr(
        copy_handler, "run_on_connection_loop", lambda coro, timeout: asyncio.run(coro)
    )
    ctx: Any = SimpleNamespace(session=SimpleNamespace(role_id="r", user_id="ada"))
    handler = CopyHandler(SimpleNamespace(rfile=io.BytesIO(), wfile=io.BytesIO()))
    said = "COPY orders FROM STDIN"
    with pytest.raises(PermissionError, match="said so"):
        handler._handle_copy_from(ctx, said, None, "orders", None, "text", "r")
    assert recorded == [(403, said, [7] if refused_at else [], "r")]


# --- a GraphQL document's own fields -------------------------------------------------------------


@pytest.mark.parametrize(
    "query,denials",
    [("mutation { deleteOrders { affected_rows } }", 1), ("{ orders { id } }", 0)],
    ids=["mutation", "read"],
)
def test_a_mutation_the_role_is_not_offered(monkeypatch, recorded, query, denials):
    from provisa.audit import graphql

    monkeypatch.setattr(graphql, "document_table_ids", lambda _query, _ctx: [7])
    ctx: Any = None
    with audit_identity_scope("ada", "http"), pytest.raises(PermissionError, match="said so"):
        with graphql.unoffered_writes_recorded(query, "r", ctx, SimpleNamespace(model_stamp=1)):
            _refuse()
    assert recorded == [(403, query, [7], "r")] * denials


@pytest.mark.asyncio
async def test_a_generated_mutation_the_role_is_not_offered(monkeypatch, recorded):
    """The natural-language runner validates the document it was given itself."""
    from graphql import GraphQLSchema

    from provisa.audit import graphql
    from provisa.nl.executor import _compile_and_execute_graphql

    monkeypatch.setattr(graphql, "document_table_ids", lambda _query, _ctx: [7])
    monkeypatch.setattr("provisa.compiler.parser.parse_query", _refuse)
    state = SimpleNamespace(schemas={"r": GraphQLSchema()}, contexts={"r": object()}, model_stamp=1)
    query = "mutation { deleteOrders { affected_rows } }"
    with audit_identity_scope("ada", "http"), pytest.raises(PermissionError, match="said so"):
        await _compile_and_execute_graphql(query, "r", state, None)
    assert recorded == [(403, query, [7], "r")]
