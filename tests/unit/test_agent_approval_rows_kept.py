# Copyright (c) 2026 Kenneth Stott
# Canary: 5e81c2d4-7a93-4b06-9f2e-c13d84a6b0f7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an agent acting under a person's approval may change, and what is kept of it (REQ-2471).

The read of the rows a write touches is Provisa's, built from the write itself; every one of them
is kept before the write runs, or the write does not run; an unattended run's roles are read again
before each action; a trigger acts only for the person who saved it.
"""

# Requirements: REQ-2471

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlglot
from sqlalchemy import delete, update

from provisa.agents import approvals
from provisa.api.data import action_exec
from provisa.api.mcp import standing_approval
from provisa.api.mcp import tools as mcp_tools
from provisa.core.schema_org import agent_own_actions, user_role_assignments
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)
from tests.unit.test_agent_standing_approval import ROWS, _act, desk  # noqa: F401
from tests.unit.test_agents_chat_page import model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_library_tags_stay_with_their_environment import DEV, ORG, envs  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401  (autouse)

COVERS = "Close orders in sales.orders that shipped."
MATCHED = standing_approval.MATCHED
COUNTED = f'SELECT *, COUNT(*) OVER () AS "{MATCHED}" FROM'


def _write(sql: str, **over: Any) -> tuple[str, dict]:
    return approvals.ACT, {"covered_by": "Close orders that shipped", "sql": sql, **over}


def _read_of(sql: str) -> str | None:
    return standing_approval.touched_read(sqlglot.parse_one(sql, read="postgres"))


# -- the read is built from the write ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "read"),
    [
        ("UPDATE t SET a = 1 WHERE id = 7", "SELECT * FROM t WHERE id = 7"),
        ("UPDATE s.t AS o SET a = 1 WHERE o.id = 7", "SELECT * FROM s.t AS o WHERE o.id = 7"),
        ("UPDATE t SET a = 1", "SELECT * FROM t"),
        ("DELETE FROM t WHERE a > 2 RETURNING *", "SELECT * FROM t WHERE a > 2"),
        ("DELETE FROM t", "SELECT * FROM t"),
        (
            "WITH k AS (SELECT 7 AS id) DELETE FROM t WHERE id IN (SELECT id FROM k)",
            "WITH k AS (SELECT 7 AS id) SELECT * FROM t WHERE id IN (SELECT id FROM k)",
        ),
        ("TRUNCATE t", "SELECT * FROM t"),
        ("TRUNCATE TABLE s.t", "SELECT * FROM s.t"),
        # F5: INSERT OVERWRITE replaces every row of its table, as an UPDATE of all of them.
        ("INSERT OVERWRITE TABLE t SELECT * FROM u", "SELECT * FROM t"),
        ("INSERT INTO t REPLACE WHERE a > 1 SELECT * FROM u", "SELECT * FROM t WHERE a > 1"),
        ("INSERT INTO t (id) VALUES (1)", None),
        ("INSERT INTO t (id) VALUES (1) ON CONFLICT (id) DO NOTHING", None),
        ("INSERT INTO t SELECT * FROM u", None),
        ("SELECT 1", None),
        ("SELECT 1 UNION SELECT 2", None),
        ("CALL sales.purge()", None),
    ],
)
def test_the_read_is_the_writes_own_table_and_where(sql, read):
    expected = (
        None
        if read is None
        else sqlglot.parse_one(read, read="postgres").sql("postgres", identify=True)
    )
    got = _read_of(sql)
    assert (
        None
        if got is None
        else sqlglot.parse_one(got, read="postgres").sql("postgres", identify=True)
    ) == (expected)


@pytest.mark.parametrize(
    ("sql", "why"),
    [
        ("MERGE INTO t USING u ON t.id = u.id WHEN MATCHED THEN DELETE", "is a MERGE"),
        ("UPDATE t SET a = 1 FROM u WHERE t.id = u.id", "has from_"),
        ("DELETE FROM t USING u WHERE t.id = u.id", "has using"),
        ("WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d", "inside another statement"),
        ("INSERT INTO t (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET a = 1", "conflicts"),
        ("INSERT OR REPLACE INTO t (id) VALUES (1)", "replaces the rows"),
        ("TRUNCATE t, u", "more than one table"),
        ("TRUNCATE t CASCADE", "more than the table"),
        ("EXPLAIN ANALYZE DELETE FROM t", "is not an INSERT"),
        ("COPY t FROM '/x'", "is not an INSERT"),
        ("VACUUM t", "is not an INSERT"),
        ("DROP TABLE t", "is not an INSERT"),
        ("CREATE TABLE t AS SELECT 1", "is not an INSERT"),
    ],
)
def test_a_write_whose_rows_cannot_be_told_is_refused(sql, why):
    with pytest.raises(standing_approval.RowsNotKept, match=why):
        _read_of(sql)


async def test_the_read_given_by_the_agent_is_never_the_one_run(desk, model):  # noqa: F811
    """Review F2: an UPDATE with no WHERE and a `reads` of SELECT 1 kept SELECT 1's row."""
    await desk.approve(COVERS)
    model.script(
        [_write("UPDATE sales.orders SET status = 'closed'", reads="SELECT 1 AS x")], "Closed."
    )
    await desk.say()
    first, second = desk.ran
    assert first.sql == f'{COUNTED} "sales"."orders"'
    assert second.sql == 'UPDATE "sales"."orders" SET "status" = \'closed\''
    [did] = await desk.kept()
    assert (did["outcome"], did["earlier"]) == ("succeeded", {"rows": ROWS, "total_rows": 1})
    assert did["statement"] == second.sql


async def test_the_read_has_the_writes_where(desk, model):  # noqa: F811
    await desk.approve(COVERS)
    model.script([_write("DELETE FROM sales.orders WHERE status = 'shipped'")], "Removed.")
    await desk.say()
    first, second = desk.ran
    assert first.sql == f'{COUNTED} "sales"."orders" WHERE "status" = \'shipped\''
    assert second.sql.startswith('DELETE FROM "sales"."orders"')


async def test_a_merge_does_not_run(desk, model):  # noqa: F811
    await desk.approve(COVERS)
    merge = "MERGE INTO sales.orders o USING sales.x s ON o.id = s.id WHEN MATCHED THEN DELETE"
    model.script([_write(merge)], "I could not.")
    await desk.say()
    assert desk.ran == []
    assert "is a MERGE" in json.dumps(model.calls()[1].messages, default=str)


# -- every touched row is kept, or the write does not run --------------------------------------------


@pytest.mark.parametrize(
    "read",
    [
        {
            "columns": ["id"],
            "rows": [{"id": 1, MATCHED: 5000}],
            "total_rows": 5000,
            "truncated": True,
        },
        # A row cap of the role's cut the read: the page is whole, the rows matched are not.
        {
            "columns": ["id"],
            "rows": [{"id": 1, MATCHED: 5000}],
            "total_rows": 1,
            "truncated": False,
        },
        {
            "columns": [],
            "rows": [],
            "row_count": 0,
            "total_rows": 5000,
            "truncated": False,
            "redirect": {"row_count": 5000},
        },
    ],
    ids=["one capped page", "cut by the role's row cap", "delivered to the results store"],
)
async def test_a_write_whose_rows_are_not_all_read_does_not_run(desk, model, monkeypatch, read):  # noqa: F811
    """Review F3: only the first page was kept, and the write ran."""
    calls: list[str] = []

    async def run_sql(_state, role, sql, **_):
        calls.append(sql)
        return read

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    await desk.approve(COVERS)
    model.script(
        [_write("UPDATE sales.orders SET status = 'closed' WHERE shipped")], "I could not."
    )
    await desk.say()
    assert calls == [f'{COUNTED} "sales"."orders" WHERE "shipped"']
    [did] = await desk.kept()
    assert did["outcome"] == "failed" and "touches 5000 rows" in did["error"]
    assert did["earlier"] is None


async def test_the_rows_read_are_kept_when_the_write_then_fails(desk, model, monkeypatch):  # noqa: F811
    async def run_sql(_state, role, sql, **_):
        if sql.startswith("UPDATE"):
            raise RuntimeError("the source dropped the connection")
        rows = [{**r, MATCHED: 1} for r in ROWS]
        return {"columns": ["id"], "rows": rows, "total_rows": 1, "truncated": False}

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Failed.")
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == "failed" and "dropped the connection" in did["error"]
    assert did["earlier"] == {"rows": ROWS, "total_rows": 1}


async def test_a_question_answered_reads_from_its_statement_not_its_kept_read(desk, model):  # noqa: F811
    await desk.approve(COVERS)
    ask = (
        approvals.ASK,
        {"question": "Close order 7?", "sql": "UPDATE sales.orders SET status = 'x' WHERE id = 7"},
    )
    model.script([ask], "Asked.")
    await desk.fire()
    [question] = [a for a in await desk.kept() if a["outcome"] == "waiting"]
    async with desk.db.acquire() as conn:
        await conn.execute_core(
            update(agent_own_actions)
            .where(agent_own_actions.c.id == question["id"])
            .values(reads="SELECT 1 AS x")
        )
    answered = await desk.client.post(
        f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": True}
    )
    assert answered.status_code == 200, answered.text
    first, second = desk.ran
    assert first.sql == f'{COUNTED} "sales"."orders" WHERE "id" = 7'
    assert second.sql.startswith('UPDATE "sales"."orders"')


# -- an unattended run's roles are read before each action ------------------------------------------


async def test_a_role_taken_mid_run_stops_the_actions_after_it(desk, model, monkeypatch):  # noqa: F811
    """Review F4: the roles were read once, when the run started."""
    real = action_exec.invoke_tracked_function

    async def invoked(name, args, state, role, **kw: Any):
        out = await real(name, args, state, role, **kw)
        async with desk.db.acquire() as conn:
            await conn.execute_core(delete(user_role_assignments))
        return out

    monkeypatch.setattr(action_exec, "invoke_tracked_function", invoked)
    await desk.approve()
    model.script([_act(10), _act(20)], "Reordered once.")
    record = await desk.fire()
    assert record.outcome == "succeeded"
    assert [r.args["cost"] for r in desk.ran] == [10]
    actions = [a for a in await desk.kept() if a["command"] == "reorder"]
    assert [a["arguments"]["cost"] for a in actions] == [10]


def test_the_agent_is_offered_no_read_of_its_own():
    [act] = [
        t for t in approvals.tools(approvals.Standing(None, "t")) if t["name"] == approvals.ACT
    ]
    assert "reads" not in act["input_schema"]["properties"]
    assert approvals.Action.of({"sql": "DELETE FROM t", "reads": "SELECT 1"}) == approvals.Action(
        sql="DELETE FROM t"
    )
    assert standing_approval.RowsNotKept.__mro__[1] is ValueError


# -- a trigger acts for the person who saved it ---------------------------------------------------


def _trigger(person: str, **over: Any) -> Any:
    from provisa.core.models import ScheduledTrigger

    return ScheduledTrigger(
        **{"id": "stock", "cron": "0 6 * * *", "agent": "sales_desk", "person": person, **over}
    )


async def _load(desk, saver: str | None, *triggers: Any) -> list[dict]:  # noqa: F811
    from contextlib import nullcontext

    from provisa.audit.context import audit_identity_scope
    from provisa.core.repositories import scheduled_trigger as repo

    async with desk.db.acquire() as conn:
        with nullcontext() if saver is None else audit_identity_scope(saver, "http"):
            await repo.load_from_config(conn, list(triggers))
        return await repo.list_all(conn)


async def test_a_config_trigger_bob_saves_does_not_act_for_alice(desk):  # noqa: F811
    """Review F1: config apply and import stored the person as written."""
    with pytest.raises(ValueError, match="acts for 'alice'.*saved by 'bob'"):
        await _load(desk, "bob", _trigger("alice"))
    assert await _load(desk, "bob", _trigger("bob")) != []


async def test_with_nobody_signed_in_no_agent_trigger_is_saved(desk):  # noqa: F811
    with pytest.raises(ValueError, match="saved by nobody signed in"):
        await _load(desk, None, _trigger("alice"))
    assert await _load(desk, None) == []


async def test_alices_trigger_as_she_saved_it_passes_through_bobs_config(desk):  # noqa: F811
    [held] = await _load(desk, "alice", _trigger("alice"))
    after = await _load(desk, "bob", _trigger("alice"), _trigger("bob", id="bobs"))
    assert [t for t in after if t["id"] == "stock"] == [held]
    with pytest.raises(ValueError, match="acts for 'alice'"):
        await _load(desk, "bob", _trigger("alice", cron="* * * * *"))
    with pytest.raises(ValueError, match="acts for 'alice'"):
        await _load(desk, "bob", _trigger("alice", args={"note": "bob's words"}))
    # A webhook trigger in its place acts for nobody.
    after = await _load(desk, "bob", _trigger(None, agent=None, url="https://example.com/h"))
    [hook] = [t for t in after if t["id"] == "stock"]
    assert (hook["kind"], hook["person"]) == ("webhook", None)


async def test_only_its_person_enables_an_agent_trigger(desk):  # noqa: F811
    from provisa.audit.context import audit_identity_scope
    from provisa.core.repositories import scheduled_trigger as repo

    await _load(desk, "alice", _trigger("alice"))
    async with desk.db.acquire() as conn:
        with audit_identity_scope("bob", "http"):
            assert await repo.set_enabled(conn, "stock", False)  # disabling acts for nobody
            with pytest.raises(ValueError, match="acts for 'alice'"):
                await repo.set_enabled(conn, "stock", True)
        with audit_identity_scope("alice", "http"):
            assert await repo.set_enabled(conn, "stock", True)


async def test_a_question_whose_rows_cannot_be_told_ends_failed_when_answered(desk, model):  # noqa: F811
    await desk.approve(COVERS)
    model.script(
        [(approvals.ASK, {"question": "Close order 7?", "sql": "DELETE FROM sales.x"})], "Asked."
    )
    await desk.fire()
    [question] = [a for a in await desk.kept() if a["outcome"] == "waiting"]
    async with desk.db.acquire() as conn:
        await conn.execute_core(
            update(agent_own_actions)
            .where(agent_own_actions.c.id == question["id"])
            .values(statement="MERGE INTO t USING u ON t.id = u.id WHEN MATCHED THEN DELETE")
        )
    await desk.client.post(
        f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": True}
    )
    [ended] = [a for a in await desk.kept() if a["id"] == question["id"]]
    assert ended["outcome"] == "failed" and "is a MERGE" in ended["error"]
    assert desk.ran == []


@pytest.mark.parametrize(("role", "table"), [(4, None), (None, 4)], ids=["role's cap", "table's"])
def test_the_count_sees_past_the_row_cap_governance_adds(role, table):
    """The counted read as governance writes it, run: the cap cuts the rows, never the count."""
    import duckdb

    from provisa.compiler.stage2 import GovernanceContext
    from tests.sql_text import apply_governance

    gov = GovernanceContext()
    gov.table_map = {"t": 1}
    gov.all_columns = {1: [("id", "integer")]}
    gov.limit_ceiling = role
    if table is not None:
        gov.table_ceilings = {1: table}
    read = _read_of("UPDATE t SET id = id WHERE id > 0 /* @provisa cache=true */")
    assert read is not None and "provisa" not in read
    governed = apply_governance(standing_approval.counted(read), gov)
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT range::INTEGER AS id FROM range(1, 11)")
    rows = con.execute(governed).fetchall()
    assert len(rows) == 4 and {r[-1] for r in rows} == {10}


async def test_a_read_answered_with_a_warning_does_not_let_the_write_run(desk, model, monkeypatch):  # noqa: F811
    from provisa.core.statement_warnings import ServerWarning, tell

    calls: list[str] = []

    async def run_sql(_state, role, sql, **_):
        calls.append(sql)
        # As the pipeline tells a warning found while the rows were read.
        tell(ServerWarning("source.last_page", "the source answered its last page"), [])
        rows = [{**r, MATCHED: 1} for r in ROWS]
        return {"columns": ["id"], "rows": rows, "total_rows": 1, "truncated": False}

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'x' WHERE id = 7")], "I could not.")
    await desk.say()
    assert len(calls) == 1
    [did] = await desk.kept()
    assert did["outcome"] == "failed" and "last page" in did["error"]


async def test_a_merge_carries_no_trigger_that_acts_for_another(envs):  # noqa: F811
    """A merge writes the model a projection holds, and a projection holds no trigger: one that
    acts for alice never reaches the target by a merge (should triggers ever be projected,
    ``env_deploy.land`` must refuse them as ``refuse_acting_for_another`` does)."""
    from sqlalchemy import insert

    from provisa.core import env_merge
    from provisa.core.models import ScheduledTrigger
    from provisa.core.repositories import scheduled_trigger as repo
    from provisa.core.schema_org import scheduled_triggers

    prod, dev = envs
    alices = ScheduledTrigger(id="alices", cron="0 6 * * *", agent="sales_desk", person="alice")
    async with dev.acquire() as conn:
        await conn.execute_core(insert(scheduled_triggers).values(**repo._values(alices)))
    await env_merge.merge_model(prod, ORG, DEV, None, removals=False)
    async with prod.acquire() as conn:
        assert "alices" not in [t["id"] for t in await repo.list_all(conn)]
