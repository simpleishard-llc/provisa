# Copyright (c) 2026 Kenneth Stott
# Canary: 0c7e5b3a-91d4-4f28-a6e1-3b8d2f9c7a40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every refusal is one 403 row naming its table (REQ-1386): a refusal of a statement inside a
record that says how it ended (a GraphQL request, or a statement running steps of its own) is left
to that record; a read outside the selected domains is recorded as a write is; a statement refused
while it runs is recorded as refused; and a load the approval hook denies names its table."""

# Requirements: REQ-203, REQ-1386, REQ-2253
# ruff: noqa: F811 - pytest fixtures, imported by name

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from provisa.audit.context import audit_identity_scope, bind_request_audit
from tests.unit.test_approval_hook_every_path import _PATHS, _Hook, _every_path, asked_of  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_write_refusals_recorded import _READ, governed, recorded  # noqa: F401


def _one_read_denial(recorded: list[tuple]) -> None:
    ((status, statement, table_ids, role),) = recorded
    assert (status, table_ids, role) == (403, [1], "analyst")
    assert "SELECT" in statement and "orders" in statement


# --- a refusal inside a record that says how it ended --------------------------------------------


@pytest.mark.asyncio
@_every_path
async def test_a_denied_read_of_a_request_that_records_itself_is_its_row(
    governed, recorded, asked_of, path
):
    """``/data/graphql`` writes the request's one row; the approval hook's denial of a field's read
    is that row, not a second one."""
    asked_of(_Hook(approved=False))
    outcome = bind_request_audit()  # in this test's own context
    with pytest.raises(governed.mod.ApprovalDenied):
        await _PATHS[path](governed, _READ)
    assert recorded == []
    assert outcome.refusal_left


@pytest.mark.asyncio
async def test_a_denial_outside_a_request_is_recorded(governed, recorded):
    from provisa.audit.pipeline import write_denial

    await write_denial("DELETE FROM sales.orders", "analyst", None, None, governed.state, named=[1])
    assert recorded == [(403, "DELETE FROM sales.orders", [1], "analyst")]


# --- a read outside the selected domains ---------------------------------------------------------


@pytest.mark.asyncio
@_every_path
async def test_a_read_outside_the_selected_domains_is_one_denial(governed, recorded, path):
    from provisa.security.selected_domains import within

    with within(frozenset({"hr"})), pytest.raises(PermissionError, match="outside"):
        await _PATHS[path](governed, _READ)
    _one_read_denial(recorded)


@pytest.mark.asyncio
@_every_path
async def test_a_kept_read_outside_the_selected_domains_is_one_denial(governed, recorded, path):
    """The selection is asked of each use of a governed statement, kept or governed anew."""
    from provisa.security.selected_domains import within

    await _PATHS[path](governed, _READ)
    recorded.clear()
    with within(frozenset({"hr"})), pytest.raises(PermissionError, match="outside"):
        await _PATHS[path](governed, _READ)
    _one_read_denial(recorded)


@pytest.mark.asyncio
@_every_path
async def test_a_read_inside_the_selected_domains_is_no_denial(governed, recorded, path):
    from provisa.security.selected_domains import within

    with within(frozenset({"sales"})):
        await _PATHS[path](governed, _READ)
    assert [row for row in recorded if row[0] == 403] == []


# --- refused while it runs -----------------------------------------------------------------------


@pytest.fixture
def terminal(governed, monkeypatch):
    """The pipeline's terminal over the stand-in state, once the plan is built: no engine to wake,
    no copy to make, no answer kept, no permits; what the plan's terminal does is the test's."""
    mod = governed.mod

    async def _no_answer(*_args, **_named):
        return None

    def run(step):
        monkeypatch.setattr(
            mod,
            "answers_in_force",
            lambda _s: SimpleNamespace(wakes=False, asks_residency=lambda _p: False),
        )
        monkeypatch.setattr(mod, "check_response_cache", _no_answer)
        monkeypatch.setattr(
            "provisa.federation.live_concurrency.acquire_plan_permits", lambda *_a: nullcontext()
        )
        monkeypatch.setattr(mod, "_run_plan_terminal", step)

    return run


@pytest.mark.asyncio
@_every_path
async def test_a_statement_refused_while_it_runs_is_one_denial(governed, recorded, terminal, path):
    plan = await _PATHS[path](governed, _READ)
    recorded.clear()

    async def _refused(*_args, **_named):
        raise PermissionError("said so")

    terminal(_refused)
    with pytest.raises(PermissionError, match="said so"):
        await governed.mod._execute_plan_in_org(plan, governed.state)
    _one_read_denial(recorded)


@pytest.mark.asyncio
@_every_path
async def test_a_step_refused_inside_a_running_statement_is_its_row(
    governed, recorded, terminal, path
):
    """A statement carried out in steps of its own (a kept write's reads, a two-step write) is one
    statement: a step's refusal is the statement's, recorded once, on the statement's row."""
    from provisa.audit.pipeline import write_denial

    plan = await _PATHS[path](governed, _READ)
    recorded.clear()

    async def _step_refused(*_args, **_named):
        await write_denial("SELECT id FROM sales.orders", "analyst", None, None, governed.state)
        raise PermissionError("said so")

    terminal(_step_refused)
    with pytest.raises(PermissionError, match="said so"):
        await governed.mod._execute_plan_in_org(plan, governed.state)
    _one_read_denial(recorded)


@pytest.mark.asyncio
async def test_a_statement_that_fails_while_it_runs_is_no_denial(governed, recorded, terminal):
    plan = await _PATHS["raw"](governed, _READ)
    recorded.clear()

    async def _failed(*_args, **_named):
        raise RuntimeError("broke")

    terminal(_failed)
    with pytest.raises(RuntimeError, match="broke"):
        await governed.mod._execute_plan_in_org(plan, governed.state)
    assert [row[0] for row in recorded] == [500]


@pytest.mark.parametrize(
    "failure,status",
    [(PermissionError("said so"), 403), (RuntimeError("broke"), 500)],
    ids=["refused", "failed"],
)
def test_the_status_a_failure_is_recorded_with(failure, status):
    from provisa.audit.pipeline import failed_status

    assert failed_status(failure) == status
    tier = RuntimeError("ceiling")
    tier.status_code = 402  # type: ignore[attr-defined]
    assert failed_status(tier) == 402


# --- a load the approval hook denies -------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_load_the_hook_denies_names_its_table(governed, recorded, asked_of):
    """pgwire's COPY ... FROM STDIN and the ingest endpoint are asked for as a load into a table."""
    asked_of(_Hook(approved=False))
    said = "COPY orders FROM STDIN"
    with pytest.raises(governed.mod.ApprovalDenied):
        await governed.mod.approved_load(said, "analyst", governed.state, None, 1, ["id"])
    assert recorded == [(403, said, [1], "analyst")]


@pytest.mark.asyncio
async def test_kept_values_the_hook_refuses_name_their_table(governed, recorded, asked_of):
    asked_of(_Hook(approved=False))
    said = "values kept of orders"
    with audit_identity_scope("ada", "http"), pytest.raises(governed.mod.ApprovalDenied):
        await governed.mod.approved_kept_read(said, "analyst", governed.state, None, {1: ["id"]})
    assert recorded == [(403, said, [1], "analyst")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,status",
    [(PermissionError("said so"), 403), (RuntimeError("broke"), 500)],
    ids=["refused", "failed"],
)
async def test_a_graphql_mutation_refused_while_it_runs_answers_403(monkeypatch, failure, status):
    """The request's own row records the status it answers (``endpoint.answered_status``)."""
    from fastapi import HTTPException
    from graphql import parse

    from provisa.api.data import mutations

    async def _planned(*_args, **_named):
        return object()

    async def _run(*_args, **_named):
        raise failure

    monkeypatch.setattr(mutations, "_split_action_fields", lambda *_a: ([], ["deleteOrders"]))
    monkeypatch.setattr(
        mutations, "compile_mutation", lambda *_a: [SimpleNamespace(response_key="deleteOrders")]
    )
    monkeypatch.setattr(mutations, "_planned_write", _planned)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _run)
    document = parse("mutation { deleteOrders(where: {id: {eq: 1}}) { affected_rows } }")
    state = SimpleNamespace(source_types={})
    with pytest.raises(HTTPException) as answered:
        await mutations._handle_mutation(document, None, state, None, "r")
    assert answered.value.status_code == status


@pytest.mark.asyncio
async def test_a_kept_answer_outside_the_selected_domains_is_one_denial(governed, recorded):
    """A request whose pre-key names a kept answer is asked the selection before it is served."""
    from provisa.security.selected_domains import within

    mod = governed.mod
    statement = await mod.govern_statement(_READ, "analyst")
    recorded.clear()
    kept = object.__new__(mod._PreKeyed)
    for name, value in {
        "audit_text": _READ,
        "parsed": statement.parsed,
        "gov_ctx": statement.gov_ctx,
        "table_ids": statement.table_ids,
        "embedded": None,
    }.items():
        object.__setattr__(kept, name, value)
    pending = SimpleNamespace(cached=lambda: kept)
    with within(frozenset({"hr"})), pytest.raises(PermissionError, match="outside"):
        await mod._pre_keyed_plan(pending, governed.state, "analyst")
    _one_read_denial(recorded)
