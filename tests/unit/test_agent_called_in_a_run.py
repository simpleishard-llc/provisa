# Copyright (c) 2026 Kenneth Stott
# Canary: 7c69f1af-302a-4b2b-890f-7c7116d9bd24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2471, REQ-2478: an agent a run a trigger started calls is held to that run's approval.

Whichever way it is called, what its person withdrew or lost is looked at before each of its steps,
as before each step of the run itself, and once more as it has answered: a statement that takes its
rows from the agent is made after that.
"""

# Requirements: REQ-2471, REQ-2478

from __future__ import annotations

import pytest
import sqlglot
from sqlalchemy import delete, update

from provisa.agents import approvals
from provisa.agents.as_command import command_of
from provisa.api.data import action_exec
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import tools as mcp_tools
from provisa.core import command_hints
from provisa.core.repositories import agent as agent_repo
from provisa.core.schema_org import agents, user_role_assignments
from provisa.pgwire._pipeline import _localize_inline_commands
from tests.unit.improvement_news import no_improvement_news  # noqa: F401
from tests.unit.test_agent_standing_approval import ROWS, desk  # noqa: F401
from tests.unit.test_agents_chat_page import model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key, _state  # noqa: F401

INVOKE = action_exec.invoke_tracked_function  # the real one: desk stands in for it
QUESTION = "How are sales?"
FIXED = [
    {"name": "one", "does": "query", "sql": "SELECT id, status FROM sales.orders WHERE id = 1"},
    {"name": "two", "does": "query", "sql": "SELECT id, status FROM sales.orders WHERE id = 2"},
    {"name": "said", "does": "text", "text": "Read both.", "gives": "answer"},
]


def _read(n: int) -> tuple[str, dict]:
    return ("run_sql", {"sql": f"SELECT id, status FROM sales.orders WHERE id = {n}"})


async def _by_sql(state) -> None:
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    sql = f"SELECT * FROM refund_desk('{QUESTION}')"
    await maybe_invoke_registered_function(ClientStatement(sql), "viewer", state)


async def _by_cypher(state) -> None:
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call("CALL refund_desk($q) YIELD text RETURN text", {"q": QUESTION})
    await action_exec.run_cypher_call(call, state, "viewer")


async def _by_graphql(state) -> None:
    from graphql import parse

    from provisa.api.data.mutations import _execute_action_field

    asked = parse(f'{{ refund_desk(question: "{QUESTION}") }}')
    [field] = asked.definitions[0].selection_set.selections  # type: ignore[attr-defined]
    await _execute_action_field("refund_desk", field, state, {}, role_id="viewer")


#: The languages a statement calls it in. The statement is the run's read of order 0, which the
#: stand-in for run_sql below makes in the language: it is reached inside the run's own step.
STATEMENTS = {"sql": _by_sql, "cypher": _by_cypher, "graphql": _by_graphql}


def _act(sql: str) -> tuple[str, dict]:
    return (approvals.ACT, {"covered_by": "Reorder stock when it is short", "sql": sql})


#: The steps of the run whose statement takes rows from the agent, and what is made up to the
#: agent's last answer: the orders it read, and the read of the rows an UPDATE will change.
TAKES_ROWS = {
    "INSERT": (
        _act("INSERT INTO sales.orders (id, status) SELECT 9, r.text FROM refund_desk('q') AS r"),
        [1],
    ),
    "UPDATE": (
        _act(
            "UPDATE sales.orders SET status = 'x' WHERE status IN "
            "(SELECT r.text FROM refund_desk('q') AS r)"
        ),
        [1, "SELECT", 1],
    ),
    "SELECT": (
        (
            "run_sql",
            {"sql": "SELECT o.id, r.text FROM sales.orders AS o CROSS JOIN refund_desk('q') AS r"},
        ),
        [1],
    ),
}


@pytest.fixture
async def run(desk, model, monkeypatch):  # noqa: F811
    """Fire sales_desk's trigger. By itself it reads orders 1 and 2; else refund_desk, called
    ``how``, reads them; called by a statement that takes its rows (TAKES_ROWS), it reads order 1
    alone. ``lost`` is taken from alice as the first of them is read, or as the last read before
    that statement is. The agents begun, the orders read and the statements made, in turn, and the
    trigger's record."""
    for name, value in vars(_state()).items():
        if name not in vars(desk.state):
            setattr(desk.state, name, value)
    desk.state.model_stamp = 1
    monkeypatch.setattr("provisa.audit.pipeline.enqueue_audit", lambda *a, **k: None)
    monkeypatch.setattr(action_exec, "invoke_tracked_function", INVOKE)
    command_hints._held.clear()
    command_hints._written.clear()
    real, run_chat = mcp_tools.run_sql, chat_mod.run_chat
    reads: list[int | str] = []
    begun: list[str] = []

    async def _lose(lost: str) -> None:
        if lost == "attribute":
            desk.state.user_attributes["alice"] = {"region": "west"}
        async with desk.db.acquire() as conn:
            if lost == "approval":
                await approvals.withdraw(conn, "sales_desk", "alice")
            if lost == "role":
                a = user_role_assignments
                await conn.execute_core(delete(a).where(a.c.user_id == "alice"))

    async def _run(how: str, lost: str):
        async with desk.db.acquire() as conn:
            for name, given in (
                ("sales_desk", {"commands": ["refund_desk"]}),
                ("refund_desk", {"contract": {}} | ({"plan": FIXED} if how == "plan" else {})),
            ):
                await conn.execute_core(update(agents).where(agents.c.name == name).values(**given))
            stored = await agent_repo.list_all(conn)
        kept = dict(desk.state.tracked_functions)
        desk.state.tracked_functions = kept | {a["name"]: command_of(a, kept) for a in stored}

        lost_at = TAKES_ROWS[how][1] if how in TAKES_ROWS else [1]

        async def run_sql(state, role, sql, **given):
            if "refund_desk" in sql:
                # As the pipeline does: the agents a statement names answer, then it is made.
                tree = sqlglot.parse_one(sql, read="postgres")
                assert await _localize_inline_commands(tree, role, state)
                reads.append(sql.split(" ", 1)[0])
                return {"row_count": len(ROWS), **await real(state, role, sql, **given)}
            order = int(sql.rsplit(" ", 1)[-1])
            if order == 0:
                await STATEMENTS[how](state)
            else:
                reads.append(order)
            # The count a read says beside its rows, which desk's own stand-in leaves out.
            answer = {"row_count": len(ROWS), **await real(state, role, sql, **given)}
            if reads == lost_at:
                await _lose(lost)
            return answer

        monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
        called = ("call_command", {"name": "refund_desk", "arguments": {"question": QUESTION}})
        both = ([_read(1)], [_read(2)], "Read both.")
        replies = {
            "sales_desk": {
                "itself": both,
                **dict.fromkeys(("command", "plan"), ([called], "Told.")),
                **{verb: ([step], "Done.") for verb, (step, _) in TAKES_ROWS.items()},
            }.get(how, ([_read(0)], "Told.")),
            "refund_desk": ([_read(1)], "open") if how in TAKES_ROWS else both,
        }

        def started(*args, **given):
            begun.append(given["agent"].name)
            if given["agent"].name == "sales_desk" or how != "plan":
                model.script(*replies[given["agent"].name])
            return run_chat(*args, **given)

        monkeypatch.setattr(chat_mod, "run_chat", started)
        await desk.approve()
        return begun, reads, await desk.fire()

    return _run


HOW = ["itself", "command", "plan", *STATEMENTS]


@pytest.mark.parametrize("how", HOW)
async def test_with_nothing_lost_it_makes_every_read(run, how):
    begun, reads, record = await run(how, "nothing")
    assert begun == ["sales_desk"] + ["refund_desk"] * (how != "itself")
    assert reads == [1, 2]
    assert (record.outcome, record.error) == ("succeeded", None)


@pytest.mark.parametrize("lost", ["approval", "role", "attribute"])
@pytest.mark.parametrize("how", HOW)
async def test_a_step_after_it_is_lost_is_not_made(run, how, lost):
    begun, reads, record = await run(how, lost)
    assert begun == ["sales_desk"] + ["refund_desk"] * (how != "itself")
    assert reads == [1]
    assert record.outcome == "refused"


@pytest.mark.parametrize("how", TAKES_ROWS)
async def test_with_nothing_lost_a_statement_takes_the_agents_rows(run, how):
    _begun, reads, record = await run(how, "nothing")
    assert reads == [*TAKES_ROWS[how][1], how]
    assert (record.outcome, record.error) == ("succeeded", None)


@pytest.mark.parametrize("lost", ["approval", "role", "attribute"])
@pytest.mark.parametrize("how", TAKES_ROWS)
async def test_a_statement_is_not_made_when_it_is_lost_as_the_agent_answers(run, how, lost):
    _begun, reads, record = await run(how, lost)
    assert reads == TAKES_ROWS[how][1]
    assert record.outcome == "refused"
