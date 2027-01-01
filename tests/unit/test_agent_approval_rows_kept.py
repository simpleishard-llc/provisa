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
from uuid import UUID

import pytest
import sqlglot
from sqlalchemy import delete, update

from provisa.agents import approvals
from provisa.api.data import action_exec
from provisa.api.mcp import standing_approval
from provisa.api.mcp import tools as mcp_tools
from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads
from provisa.security.masking import MaskingRule, MaskType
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
        # R2 (lead decision 2026-12-26): a write runs held to the keys its read returned, and
        # these take no condition to hold them by.
        ("TRUNCATE t", "no condition to hold it"),
        ("TRUNCATE TABLE s.t", "no condition to hold it"),
        ("TRUNCATE t, u", "no condition to hold it"),
        ("INSERT OVERWRITE TABLE t SELECT * FROM u", "replaces existing rows"),
        ("INSERT INTO t REPLACE WHERE a > 1 SELECT * FROM u", "replaces existing rows"),
        # The read would read the CTE, and the write the table of its name.
        ("WITH t AS (SELECT 7 AS id) DELETE FROM t", "names a CTE 't'"),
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
    assert (first.live, second.live) == (True, False)  # R3: the read is the source's own
    # Held to the key of each row its read returned (R2).
    assert second.sql == 'UPDATE "sales"."orders" SET "status" = \'closed\' WHERE ("id" IN (7))'
    [did] = await desk.kept()
    assert (did["outcome"], did["earlier"]) == ("succeeded", {"rows": ROWS, "total_rows": 1})
    assert did["statement"] == 'UPDATE "sales"."orders" SET "status" = \'closed\''


async def test_the_read_has_the_writes_where(desk, model):  # noqa: F811
    await desk.approve(COVERS)
    model.script([_write("DELETE FROM sales.orders WHERE status = 'shipped'")], "Removed.")
    await desk.say()
    first, second = desk.ran
    assert first.sql == f'{COUNTED} "sales"."orders" WHERE "status" = \'shipped\''
    assert second.sql == (
        'DELETE FROM "sales"."orders" WHERE ("status" = \'shipped\') AND ("id" IN (7))'
    )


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
    # R4: the role taken ends the run, refused as one started without it is.
    assert record.outcome == "refused"
    assert [r.args["cost"] for r in desk.ran] == [10]
    actions = [a for a in await desk.kept() if a["command"] == "reorder"]
    assert [a["arguments"]["cost"] for a in actions] == [10]


async def test_a_role_taken_mid_run_stops_every_step_after_it(desk, model, monkeypatch):  # noqa: F811
    """Review 2 R4: act stopped, but a read after it still ran as the taken role, and the run's
    closing words were kept and listed for the person."""
    real = action_exec.invoke_tracked_function

    async def invoked(name, args, state, role, **kw: Any):
        out = await real(name, args, state, role, **kw)
        async with desk.db.acquire() as conn:
            await conn.execute_core(delete(user_role_assignments))
        return out

    monkeypatch.setattr(action_exec, "invoke_tracked_function", invoked)
    await desk.approve()
    model.script(
        [_act(10), ("run_sql", {"sql": "SELECT * FROM sales.orders"}), _act(20)], "Read it."
    )
    record = await desk.fire()
    assert record.outcome == "refused"
    assert [(r.role, getattr(r, "command", None)) for r in desk.ran] == [("viewer", "reorder")]
    assert [a for a in await desk.kept() if a["outcome"] == approvals.SAID] == []


async def test_a_role_taken_after_the_last_step_keeps_no_closing_words(desk, model, monkeypatch):  # noqa: F811
    real = action_exec.invoke_tracked_function

    async def invoked(name, args, state, role, **kw: Any):
        out = await real(name, args, state, role, **kw)
        async with desk.db.acquire() as conn:
            await conn.execute_core(delete(user_role_assignments))
        return out

    monkeypatch.setattr(action_exec, "invoke_tracked_function", invoked)
    await desk.approve()
    model.script([_act(10)], "Reordered, and here is what I saw.")
    record = await desk.fire()
    assert record.outcome == "refused"
    assert [a for a in await desk.kept() if a["outcome"] == approvals.SAID] == []


async def _withdrawn_after_the_first_action(desk, monkeypatch) -> None:  # noqa: F811
    real = action_exec.invoke_tracked_function

    async def invoked(name, args, state, role, **kw: Any):
        out = await real(name, args, state, role, **kw)
        async with desk.db.acquire() as conn:
            await approvals.withdraw(conn, "sales_desk", "alice")
        return out

    monkeypatch.setattr(action_exec, "invoke_tracked_function", invoked)


async def test_an_approval_withdrawn_mid_run_stops_every_step_after_it(desk, model, monkeypatch):  # noqa: F811
    """Review 3 N3: the roles were checked against the approval as loaded when the run began, so
    after a withdrawal reads and the closing words went on."""
    await _withdrawn_after_the_first_action(desk, monkeypatch)
    await desk.approve()
    model.script(
        [_act(10), ("run_sql", {"sql": "SELECT * FROM sales.orders"}), _act(20)], "Read it."
    )
    record = await desk.fire()
    assert record.outcome == "refused"
    assert [(r.role, getattr(r, "command", None)) for r in desk.ran] == [("viewer", "reorder")]
    assert [a for a in await desk.kept() if a["outcome"] == approvals.SAID] == []


async def test_an_approval_withdrawn_after_the_last_step_keeps_no_closing_words(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    await _withdrawn_after_the_first_action(desk, monkeypatch)
    await desk.approve()
    model.script([_act(10)], "Reordered, and here is what I saw.")
    record = await desk.fire()
    assert record.outcome == "refused"
    assert [a for a in await desk.kept() if a["outcome"] == approvals.SAID] == []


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
    """A merge writes the model a projection holds, and a projection holds no agent trigger: one
    that acts for alice never reaches the target by a merge, and the target's own stays."""
    from sqlalchemy import insert

    from provisa.core import env_merge
    from provisa.core.models import ScheduledTrigger
    from provisa.core.repositories import scheduled_trigger as repo
    from provisa.core.schema_org import scheduled_triggers

    prod, dev = envs
    alices = ScheduledTrigger(id="alices", cron="0 6 * * *", agent="sales_desk", person="alice")
    async with dev.acquire() as conn:
        await conn.execute_core(insert(scheduled_triggers).values(**repo._values(alices)))
    own = alices.model_copy(update={"id": "prods-own"})
    async with prod.acquire() as conn:
        await conn.execute_core(insert(scheduled_triggers).values(**repo._values(own)))
    for removals in (False, True):
        await env_merge.merge_model(prod, ORG, DEV, None, removals=removals)
        async with prod.acquire() as conn:
            assert [t["id"] for t in await repo.list_all(conn)] == ["prods-own"]


async def test_a_deployed_tree_holds_no_trigger_that_acts_for_a_person(envs):  # noqa: F811
    """A tree can be written by hand: one naming an agent trigger, or a trigger with the id of an
    agent trigger the environment holds, is refused whole."""
    from sqlalchemy import insert

    from provisa.core.env_deploy import DeployError, deploy_tree
    from provisa.core.env_project import project
    from provisa.core.environments import org_schema
    from provisa.core.models import ScheduledTrigger
    from provisa.core.repositories import scheduled_trigger as repo
    from provisa.core.schema_org import scheduled_triggers

    prod, _ = envs
    alices = ScheduledTrigger(id="alices", cron="0 6 * * *", agent="sales_desk", person="alice")
    posts = ScheduledTrigger(id="alices", cron="0 6 * * *", url="https://example.com/x")
    async with prod.acquire() as conn:
        tree = await project(conn, org_schema(ORG))

    def with_trigger(trigger: ScheduledTrigger) -> dict:
        body = {k: v for k, v in repo._values(trigger).items() if k != "id" and v is not None}
        return {**tree, "triggers/alices.yaml": body}

    with pytest.raises(DeployError, match="acts for a person"):
        await deploy_tree(prod, ORG, None, with_trigger(alices), ref="test")
    async with prod.acquire() as conn:
        await conn.execute_core(insert(scheduled_triggers).values(**repo._values(alices)))
    with pytest.raises(DeployError, match="'alices' is an agent trigger's"):
        await deploy_tree(prod, ORG, None, with_trigger(posts), ref="test")
    async with prod.acquire() as conn:
        assert [t["person"] for t in await repo.list_all(conn)] == ["alice"]


# -- the write runs held to the keys its read returned (review 2, R2) ------------------------------

VOLATILE = "DELETE FROM t WHERE random() < 0.5"


def test_a_where_that_picks_other_rows_when_it_runs_changes_no_row_its_read_did_not_return():
    """Review 2 R2: the read kept 499 rows; the delete then removed 541, 272 of them never read.
    Rows that came to hold the WHERE between the read and the write are not changed."""
    import duckdb

    stable = "DELETE FROM t WHERE v > 500"
    read = _read_of(stable)
    assert read is not None
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT range::INTEGER AS id, range AS v FROM range(1, 1001)")
    names = ["id", "v", MATCHED]
    rows = [
        dict(zip(names, r, strict=True))
        for r in con.execute(standing_approval.counted(read)).fetchall()
    ]
    kept = {r["id"] for r in rows}
    assert len(kept) == 500
    con.execute("UPDATE t SET v = 1000 WHERE id <= 100")  # come to hold the WHERE since
    write = standing_approval.pinned(stable, (("id", "integer"),), [{"id": r["id"]} for r in rows])
    deleted = {r[0] for r in con.execute(write + " RETURNING id").fetchall()}
    assert deleted == kept


@pytest.mark.parametrize(
    "sql",
    [
        VOLATILE,
        "UPDATE t SET a = 1 WHERE id IN (SELECT id FROM u ORDER BY random() LIMIT 3)",
        "WITH k AS (SELECT id FROM u WHERE random() < 0.1) DELETE FROM t WHERE id IN "
        "(SELECT id FROM k)",
        "UPDATE t SET a = 1 WHERE token = gen_random_uuid()",
        "DELETE FROM t WHERE at < clock_timestamp()",
        "DELETE FROM t WHERE id = nextval('s')",
    ],
)
def test_a_write_whose_where_differs_each_time_it_is_evaluated_is_refused(sql):
    """Review 3 N1: with a key the source does not hold unique, a WHERE that answered otherwise
    the second time let a row the read never returned be deleted."""
    with pytest.raises(standing_approval.RowsNotKept, match="differs each time"):
        _read_of(sql)


def test_a_write_that_sets_a_value_that_differs_each_time_still_runs():
    assert _read_of("UPDATE t SET token = gen_random_uuid() WHERE id = 7") == (
        'SELECT * FROM "t" WHERE "id" = 7'
    )


async def test_a_volatile_write_through_act_is_refused(desk, model):  # noqa: F811
    await desk.approve("Delete orders in sales.orders at random.")
    model.script(
        [_write("DELETE FROM sales.orders WHERE random() < 0.5", covered_by="at random")], "No."
    )
    await desk.say()
    assert desk.ran == []
    told = json.dumps(model.calls()[1].messages, default=str)
    assert "differs each time it is evaluated" in told


async def test_a_write_on_a_table_with_no_registered_key_is_refused_by_name(desk, model):  # noqa: F811
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.notes SET status = 'x' WHERE status = 'y'")], "No.")
    await desk.say()
    assert desk.ran == []
    told = json.dumps(model.calls()[1].messages, default=str)
    assert "sales" in told and "has no registered key" in told


@pytest.mark.parametrize(
    ("rows", "why"),
    [
        ([{"id": None}], "has no key"),
        ([{"id": 1}, {"id": 1}], "share a key"),
        ([{"id": [1]}], "cannot hold the write"),
    ],
)
def test_rows_whose_keys_do_not_tell_them_apart_hold_no_write(rows, why):
    with pytest.raises(standing_approval.RowsNotKept, match=why):
        standing_approval.pinned('DELETE FROM "t"', (("id", "integer"),), rows)


def test_a_write_whose_read_returned_no_row_changes_none():
    assert standing_approval.pinned('DELETE FROM "t" WHERE "a" > 1', (("id", "integer"),), []) == (
        'DELETE FROM "t" WHERE ("a" > 1) AND (FALSE)'
    )


def test_a_composite_key_holds_each_row_by_all_its_columns():
    assert standing_approval.pinned(
        'UPDATE "t" SET "a" = 1',
        (("k", "text"), ("n", "integer")),
        [{"k": "x", "n": 1}, {"k": "y", "n": 2}],
    ) == (
        'UPDATE "t" SET "a" = 1 WHERE '
        '(("k" = CAST(\'x\' AS TEXT) AND "n" = 1) OR ("k" = CAST(\'y\' AS TEXT) AND "n" = 2))'
    )


@pytest.mark.parametrize(
    ("value", "data_type", "written"),
    [
        (
            UUID("6f1c2a3e-1b2c-4d5e-8f90-123456789abc"),
            "uuid",
            "CAST('6f1c2a3e-1b2c-4d5e-8f90-123456789abc' AS UUID)",
        ),
        ("12345.67", "decimal(10,2)", "CAST('12345.67' AS DECIMAL(10, 2))"),
        ("2026-12-26", "date", "CAST('2026-12-26' AS DATE)"),
        ("2026-12-26T10:00:00Z", "timestamptz", "CAST('2026-12-26T10:00:00Z' AS TIMESTAMPTZ)"),
        (2**60 + 1, "bigint", str(2**60 + 1)),
    ],
    ids=["uuid", "decimal as its digits", "date as its text", "instant as its text", "bigint"],
)
def test_a_key_is_written_back_as_a_value_of_its_columns_type(value, data_type, written):
    """A key comes back as JSON writes it (serialize.result_records): a decimal, a date and an
    instant as text, a UUID as itself. It holds the write as a value of its column's type."""
    assert standing_approval.pinned('DELETE FROM "t"', (("id", data_type),), [{"id": value}]) == (
        f'DELETE FROM "t" WHERE ("id" IN ({written}))'
    )


def _keyed(**over: Any) -> Any:
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.table_map = {"s.t": 1}
    gov.all_columns = {1: [("k", "text"), ("n", "integer"), ("a", "text")]}
    gov.visible_columns = {1: None}
    for name, value in over.items():
        setattr(gov, name, value)
    return gov


_MASK = MaskingRule(mask_type=MaskType.constant, value="***")
_FAKE = MaskingRule(mask_type=MaskType.fake, value=None)
# A meta-role whose second member is not served k: a row only it admits reads k as NULL.
_MEMBERS = MemberReads(
    flags=("region = 'US'", "region = 'EU'"),
    columns={
        "k": ((PLAIN, None, "text"), (HIDDEN, None, "text")),
        "n": ((PLAIN, None, "integer"), (PLAIN, None, "integer")),
        "a": ((PLAIN, None, "text"), (PLAIN, None, "text")),
    },
)

_TABLES = [
    {
        "id": 1,
        "columns": [
            {"column_name": "k", "is_primary_key": True},
            {"column_name": "n", "is_primary_key": True},
            {"column_name": "a", "is_primary_key": False},
        ],
    }
]


def test_the_key_is_the_tables_registered_key_by_the_names_the_read_answers():
    target = sqlglot.parse_one('DELETE FROM "s"."t"', read="postgres").this
    assert standing_approval.registered_key(_keyed(), _TABLES, target) == (
        ("k", "text"),
        ("n", "integer"),
    )
    published = _keyed(published_name={(1, "n"): "number"})
    assert standing_approval.registered_key(published, _TABLES, target) == (
        ("k", "text"),
        ("number", "integer"),
    )


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"visible_columns": {1: frozenset({"k", "a"})}}, r"as it is stored \(n\)"),
        ({"masking_rules": {(1, "k"): (_MASK, "text")}}, r"as it is stored \(k\)"),
        ({"masking_rules": {(1, "n"): (_FAKE, "integer")}}, r"as it is stored \(n\)"),
        ({"member_reads": {1: _MEMBERS}}, r"as it is stored \(k\)"),
    ],
    ids=[
        "a key column hidden from the role",
        "a key column masked",
        "a key column faked",
        "a key column one member of a meta-role does not read",
    ],
)
def test_a_key_the_role_does_not_read_whole_holds_no_write(over, why):
    """Review 2 R2: a pin on a key read otherwise than it is stored may reach rows never read."""
    target = sqlglot.parse_one('DELETE FROM "s"."t"', read="postgres").this
    with pytest.raises(standing_approval.RowsNotKept, match=why):
        standing_approval.registered_key(_keyed(**over), _TABLES, target)


# -- a write that changed another number of rows than its read returned (review 3, N1) -------------


@pytest.mark.parametrize(
    ("changed", "said"), [(2, "changed 2"), (0, "changed 0"), (None, "did not say")]
)
async def test_a_write_that_changed_other_than_its_rows_read_ends_failed(
    desk,  # noqa: F811
    model,  # noqa: F811
    changed,
    said,
):
    """Review 3 N1: a key the source does not hold unique let a twin the read never returned
    change with the row it did."""
    desk.changes["rows"] = changed
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Hm.")
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == "failed"
    assert said in did["error"] and "held to the 1 rows" in did["error"]
    assert did["earlier"] == {"rows": ROWS, "total_rows": 1}


@pytest.mark.parametrize(("returned", "outcome"), [(ROWS, "succeeded"), (ROWS * 2, "failed")])
async def test_a_write_with_returning_is_counted_by_the_rows_it_answers(
    desk,  # noqa: F811
    model,  # noqa: F811
    returned,
    outcome,
):
    """A driver reports no count beside the rows a RETURNING answers (executor.drivers)."""
    desk.changes["returned"] = returned
    await desk.approve(COVERS)
    model.script(
        [_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7 RETURNING id")], "Done."
    )
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == outcome


async def test_a_write_that_changed_its_rows_read_succeeds(desk, model):  # noqa: F811
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    await desk.say()
    [did] = await desk.kept()
    assert did["outcome"] == "succeeded"


# -- earlier values are shown only to a role that still reads them as they were read (review 3, N2)


async def _closed_order_7(desk, model) -> None:  # noqa: F811
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    await desk.say()
    [did] = await desk.kept()
    assert (did["earlier"], did["withheld"]) == ({"rows": ROWS, "total_rows": 1}, False)


async def test_earlier_values_are_withheld_once_their_column_is_masked(desk, model):  # noqa: F811
    """Review 3 N2: the earlier rows were listed under whatever role the person acts as now."""
    await _closed_order_7(desk, model)
    rule = MaskingRule(mask_type=MaskType.constant, value="***")
    desk.governance.masking_rules[(1, "status")] = (rule, "text")
    [did] = await desk.kept()
    assert (did["earlier"], did["withheld"]) == (None, True)


async def test_earlier_values_are_withheld_once_rows_are_filtered(desk, model):  # noqa: F811
    await _closed_order_7(desk, model)
    desk.governance.rls_rules[1] = sqlglot.parse_one("region = 'east'")
    [did] = await desk.kept()
    assert (did["earlier"], did["withheld"]) == (None, True)


async def test_earlier_values_are_withheld_from_another_role(desk, model):  # noqa: F811
    await _closed_order_7(desk, model)
    desk.governance.role_id = "auditor"
    [did] = await desk.kept()
    assert (did["earlier"], did["withheld"]) == (None, True)


async def test_earlier_values_are_withheld_once_their_table_is_gone(desk, model):  # noqa: F811
    await _closed_order_7(desk, model)
    del desk.governance.table_map["sales.orders"]
    [did] = await desk.kept()
    assert (did["earlier"], did["withheld"]) == (None, True)


# -- an approval withdrawn while the rows a write touches are read (review 4, N3-bis) -------------


async def _withdrawn_during_the_read(desk, monkeypatch) -> list[str]:  # noqa: F811
    """The approval is withdrawn inside the read of the rows the write touches; what ran."""
    calls: list[str] = []

    async def run_sql(_state, role, sql, answered=None, **_: Any):
        calls.append(sql)
        if sql.startswith("SELECT"):
            async with desk.db.acquire() as conn:
                await approvals.withdraw(conn, "sales_desk", "alice")
            rows = [{**r, MATCHED: 1} for r in ROWS]
            return {"columns": ["id"], "rows": rows, "total_rows": 1, "truncated": False}
        if answered is not None:
            answered(None, type("R", (), {"rowcount": 1, "column_names": [], "rows": []})())
        return {"columns": [], "rows": [], "total_rows": 0, "truncated": False}

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    return calls


async def test_an_approval_withdrawn_during_the_read_stops_the_write_in_a_conversation(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    calls = await _withdrawn_during_the_read(desk, monkeypatch)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    await desk.say()
    assert [c for c in calls if not c.startswith("SELECT")] == []
    [did] = await desk.kept()
    assert did["outcome"] == "failed" and "withdrawn or changed the approval" in did["error"]
    # The rows read before it stopped stay kept with it.
    assert did["earlier"] == {"rows": ROWS, "total_rows": 1}


async def test_an_approval_withdrawn_during_the_read_stops_the_write_in_a_trigger_run(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    calls = await _withdrawn_during_the_read(desk, monkeypatch)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    record = await desk.fire()
    assert record.outcome == "refused"
    assert [c for c in calls if not c.startswith("SELECT")] == []
    [did] = [a for a in await desk.kept() if a["statement"] is not None]
    assert did["outcome"] == "failed"


async def test_a_question_answered_runs_with_no_approval_in_force(desk, model):  # noqa: F811
    """The person's own answer is the yes: the approval is not looked at again."""
    await desk.approve(COVERS)
    ask = (
        approvals.ASK,
        {"question": "Close order 7?", "sql": "UPDATE sales.orders SET status = 'x' WHERE id = 7"},
    )
    model.script([ask], "Asked.")
    await desk.fire()
    [question] = [a for a in await desk.kept() if a["outcome"] == "waiting"]
    async with desk.db.acquire() as conn:
        await approvals.withdraw(conn, "sales_desk", "alice")
    answered = await desk.client.post(
        f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": True}
    )
    assert answered.status_code == 200, answered.text
    assert desk.ran[-1].sql.startswith('UPDATE "sales"."orders"')
    [done] = [a for a in await desk.kept() if a["id"] == question["id"]]
    assert done["outcome"] == "succeeded"


# -- what an action kept, not only its earlier values, is withheld by the same rule (review 4) ----

WITHHELD = {"says": None, "arguments": None, "statement": None, "error": None, "earlier": None}


def _shown(did: dict) -> dict:
    return {k: did[k] for k in (*WITHHELD, "withheld")}


async def test_a_writes_words_statement_and_error_are_withheld_once_its_table_is_masked(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """Review 4 N2-bis: only the earlier values were withheld; the rest came back to any role."""

    async def run_sql(_state, role, sql, **_):
        if sql.startswith("UPDATE"):
            raise RuntimeError("order 7 is open and held by the desk")
        rows = [{**r, MATCHED: 1} for r in ROWS]
        return {"columns": ["id"], "rows": rows, "total_rows": 1, "truncated": False}

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Failed.")
    await desk.say()
    [did] = await desk.kept()
    assert did["withheld"] is False and "held by the desk" in did["error"]
    rule = MaskingRule(mask_type=MaskType.constant, value="***")
    desk.governance.masking_rules[(1, "status")] = (rule, "text")
    [did] = await desk.kept()
    assert _shown(did) == {**WITHHELD, "withheld": True}
    assert did["outcome"] == "failed"


async def test_a_runs_closing_words_are_withheld_from_another_role(desk, model):  # noqa: F811
    await desk.approve()
    model.script([_act(10)], "Reordered ink; order 7 is open.")
    await desk.fire()
    said = [a for a in await desk.kept() if a["outcome"] == approvals.SAID]
    assert [a["says"] for a in said] == ["Reordered ink; order 7 is open."]
    desk.governance.role_id = "auditor"
    for did in await desk.kept():
        assert _shown(did) == {**WITHHELD, "withheld": True}, did


async def test_a_runs_closing_words_are_withheld_once_any_table_it_read_is_filtered(desk, model):  # noqa: F811
    await desk.approve()
    model.script([_act(10)], "Reordered ink; order 7 is open.")
    await desk.fire()
    desk.governance.rls_rules[2] = sqlglot.parse_one("region = 'east'")
    [said] = [a for a in await desk.kept() if a["outcome"] == approvals.SAID]
    assert _shown(said) == {**WITHHELD, "withheld": True}


async def test_a_table_registered_since_withholds_nothing(desk, model):  # noqa: F811
    await desk.approve()
    model.script([_act(10)], "Reordered ink.")
    await desk.fire()
    desk.governance.table_map["sales.new"] = 5
    desk.governance.all_columns[5] = [("id", "integer")]
    [said] = [a for a in await desk.kept() if a["outcome"] == approvals.SAID]
    assert (said["says"], said["withheld"]) == ("Reordered ink.", False)


async def test_a_row_kept_with_no_record_of_its_read_is_withheld(desk, model):  # noqa: F811
    await desk.approve()
    model.script([_act(10)], "Reordered ink.")
    await desk.fire()
    async with desk.db.acquire() as conn:
        await conn.execute_core(update(agent_own_actions).values(read_as=None))
    for did in await desk.kept():
        assert did["withheld"] is True


async def test_the_agents_tool_answer_withholds_earlier_values_its_role_no_longer_reads(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    async def run_sql(_state, role, sql, answered=None, **_):
        if sql.startswith("SELECT"):
            rows = [{**r, MATCHED: 1} for r in ROWS]
            return {"columns": ["id"], "rows": rows, "total_rows": 1, "truncated": False}
        # The role's read of the table changes while the write runs.
        rule = MaskingRule(mask_type=MaskType.constant, value="***")
        desk.governance.masking_rules[(1, "status")] = (rule, "text")
        if answered is not None:
            answered(None, type("R", (), {"rowcount": 1, "column_names": [], "rows": []})())
        return {"columns": [], "rows": [], "total_rows": 0, "truncated": False}

    monkeypatch.setattr(mcp_tools, "run_sql", run_sql)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    await desk.say()
    told = json.dumps(model.calls()[-1].messages, default=str)
    assert "earlierWithheld" in told
    assert '\\"earlier\\"' not in told and '"earlier"' not in told


async def _a_question_waits(desk, model) -> dict:  # noqa: F811
    await desk.approve(COVERS)
    ask = (
        approvals.ASK,
        {"question": "Close order 7?", "sql": "UPDATE sales.orders SET status = 'x' WHERE id = 7"},
    )
    model.script([ask], "Asked.")
    await desk.fire()
    [question] = [a for a in await desk.kept() if a["outcome"] == "waiting"]
    assert question["withheld"] is False
    return question


async def test_a_question_about_one_table_is_withheld_once_another_it_read_is_filtered(
    desk,  # noqa: F811
    model,  # noqa: F811
):
    """Its words may quote any table the run read, not only the one it would change."""
    question = await _a_question_waits(desk, model)
    desk.governance.rls_rules[2] = sqlglot.parse_one("region = 'east'")
    [now] = [a for a in await desk.kept() if a["id"] == question["id"]]
    assert _shown(now) == {**WITHHELD, "withheld": True}


@pytest.mark.parametrize("change", ["role", "mask"])
async def test_a_withheld_question_is_not_done_and_still_waits(desk, model, change):  # noqa: F811
    """Review 4: Do it was hidden, but the route still ran the change, and the answering role's
    read then showed what had been withheld."""
    question = await _a_question_waits(desk, model)
    ran = len(desk.ran)
    if change == "role":
        desk.governance.role_id = "auditor"
    else:
        rule = MaskingRule(mask_type=MaskType.constant, value="***")
        desk.governance.masking_rules[(2, "status")] = (rule, "text")
    answered = await desk.client.post(
        f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": True}
    )
    assert answered.status_code == 403, answered.text
    assert answered.json()["code"] == "agents.question_withheld"
    assert len(desk.ran) == ran
    [now] = [a for a in await desk.kept() if a["id"] == question["id"]]
    assert (now["outcome"], now["withheld"]) == ("waiting", True)
    dismissed = await desk.client.post(
        f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": False}
    )
    assert dismissed.status_code == 200, dismissed.text


def test_a_table_governance_knows_no_columns_of_is_read_the_same_both_ways():
    """A table of the role's map with no columns known (stage2 reads it as none) neither stops
    what is kept from being recorded nor from being shown again."""
    from types import SimpleNamespace

    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.role_id = "viewer"
    gov.table_map = {"sales.orders": 1, "orders": 1, "sales.empty": 9}
    gov.all_columns = {1: [("id", "integer")]}
    state = SimpleNamespace(roles={})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(standing_approval, "_governance", lambda _state, _role: gov)
        kept = standing_approval.reads_as_every(state, "viewer")
        assert set(json.loads(kept)["tables"]) == {"sales.orders", "orders", "sales.empty"}
        assert standing_approval.still_read_as(state, "viewer", kept)


async def test_a_question_answered_after_a_table_is_registered_is_still_shown(desk, model):  # noqa: F811
    """Review 5: the row of a question answered days later took no read_as when any table had been
    registered since, which withheld it from the person for good."""
    question = await _a_question_waits(desk, model)
    desk.governance.table_map["sales.new"] = 5
    desk.governance.all_columns[5] = [("id", "integer")]
    answered = await desk.client.post(
        f"/admin/agents/sales_desk/questions/{question['id']}", json={"run": True}
    )
    assert answered.status_code == 200, answered.text
    [now] = [a for a in await desk.kept() if a["id"] == question["id"]]
    assert (now["outcome"], now["withheld"]) == ("succeeded", False)
    assert now["earlier"] is not None and now["statement"] is not None
