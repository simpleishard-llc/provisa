# Copyright (c) 2026 Kenneth Stott
# Canary: f315e2d5-47bb-4fef-aad4-54424d2f7804
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2471 review 6: an agent's reads on a real governance context, and what a run keeps.

The governance context is built by build_governance_context from a real SchemaInput and narrowed
by a real EntitlementMask (narrow_governance). A trigger on a table its person's role does not
read does not run (N6); a model rebuilt during a run withholds what it says (N7); the role's meta
row scope is in the fingerprint (N8). Rows an earlier turn of a conversation showed stay in the
conversation after a rule changes (amendment WHEN A ROW RULE TAKES EFFECT IN A CONVERSATION).
"""

# Requirements: REQ-2471, REQ-2054, REQ-2219

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import sqlglot

from provisa.agents import approvals
from provisa.api.mcp import standing_approval
from provisa.api.mcp import tools as mcp_tools
from provisa.compiler.context import build_context
from provisa.compiler.entitlement_rule import narrow_governance
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_types import SchemaInput
from provisa.compiler.stage2 import build_governance_context
from provisa.scheduler.trigger_runs import run_trigger
from tests.pg_control_plane import ORG
from tests.unit.improvement_news import no_improvement_news  # noqa: F401
from tests.unit.test_agent_approval_rows_kept import _load, _trigger
from tests.unit.test_agent_standing_approval import desk  # noqa: F401
from tests.unit.test_agents_chat_page import model  # noqa: F401
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlement_rule import _masked
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401

ROLE = "seller"
SECRET = "987654-SECRET"


def _column(name, visible_to=(ROLE,), scope="domain"):
    return {
        "column_name": name,
        "visible_to": list(visible_to),
        "scope": scope,
        "native_filter_type": None,
        "data_type": "integer",
        "is_primary_key": name == "id",
    }


def _table(tid, domain, name, columns):
    return {
        "id": tid,
        "domain_id": domain,
        "source_id": "pg",
        "schema_name": domain,
        "table_name": name,
        "columns": columns,
        "write_ops": [],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


TABLES = [
    # 1: in the role's domain, served.
    _table(1, "sales", "orders", [_column("id"), _column("amount")]),
    # 2: in the role's domain, every column granted to another role only.
    _table(2, "sales", "secrets", [_column("id", ("other",)), _column("pin", ("other",))]),
    # 3: another domain, nothing published.
    _table(3, "catalog", "products", [_column("id"), _column("name")]),
    # 4: another domain, one column published to the role.
    _table(4, "catalog", "prices", [_column("id", scope="public"), _column("cost")]),
]


def _real_gov(mask=None, rules=None):
    role = {
        "id": ROLE,
        "description": "",
        "domain_access": ["sales"],
        "capabilities": ["usage", "query_development"],
    }
    si = SchemaInput(
        tables=TABLES,
        relationships=[],
        column_types={
            t["id"]: [ColumnMetadata(c["column_name"], "integer", True) for c in t["columns"]]
            for t in TABLES
        },
        naming_rules=[],
        role=role,
        domains=[{"id": "sales"}, {"id": "catalog"}],
    )
    ctx = build_context(si)
    gov = build_governance_context(
        ROLE,
        RLSContext(rules=rules or {}, domain_rules={}, action_rules={}),
        {},
        ctx,
        TABLES,
        role,
    )
    return narrow_governance(gov, mask)


def _state():
    return SimpleNamespace(tables=TABLES, roles={ROLE: {}})


def _real_state():
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from tests.role_state import RoleState

    role = {
        "id": ROLE,
        "description": "",
        "domain_access": ["sales"],
        "capabilities": ["usage", "query_development"],
    }
    si = SchemaInput(
        tables=TABLES,
        relationships=[],
        column_types={
            t["id"]: [ColumnMetadata(c["column_name"], "integer", True) for c in t["columns"]]
            for t in TABLES
        },
        naming_rules=[],
        role=role,
        domains=[{"id": "sales"}, {"id": "catalog"}],
    )
    return RoleState(
        contexts={ROLE: build_context(si)},
        rls_contexts={ROLE: RLSContext(rules={}, domain_rules={}, action_rules={})},
        roles={ROLE: role},
        masking_rules={},
        tables=TABLES,
        relationships=[],
        source_types={"pg": "postgresql"},
        schema_boot_id="boot",
        schema_version=1,
        compiled_query_cache=CompiledQueryCache(expires=False),
        security_high=False,
    )


# -- reads_table and the fingerprint on a real governance context ----------------------------------


def test_reads_table_on_a_real_governance_context(monkeypatch):
    """Served, all-hidden, out-of-domain unpublished, out-of-domain published; then a real
    entitlement mask that withdraws orders, and one that leaves it."""
    gov = _real_gov()
    monkeypatch.setattr(standing_approval, "_governance", lambda _s, _r: gov)
    reads = standing_approval.reads_table
    found = {
        t: reads(_state(), ROLE, t)
        for t in ("pg.sales.orders", "pg.sales.secrets", "pg.catalog.products", "pg.catalog.prices")
    }
    assert found == {
        "pg.sales.orders": True,
        "pg.sales.secrets": False,
        "pg.catalog.products": False,
        "pg.catalog.prices": True,
    }
    withdrawn = _real_gov(_masked(tables=["sales.orders"]))
    monkeypatch.setattr(standing_approval, "_governance", lambda _s, _r: withdrawn)
    assert reads(_state(), ROLE, "pg.sales.orders") is False
    kept = _real_gov(_masked(tables=["finance.revenue"]))
    monkeypatch.setattr(standing_approval, "_governance", lambda _s, _r: kept)
    assert reads(_state(), ROLE, "pg.sales.orders") is True


def test_the_fingerprint_on_a_real_governance_context(monkeypatch):
    """Two builds from the same inputs fingerprint alike; a real mask narrowing a column, a row
    rule added, each fingerprint otherwise."""
    holder = {"gov": _real_gov()}
    monkeypatch.setattr(standing_approval, "_governance", lambda _s, _r: holder["gov"])
    state = _state()
    first = standing_approval.reads_as_every(state, ROLE)
    holder["gov"] = _real_gov()
    assert standing_approval.reads_as_every(state, ROLE) == first
    assert standing_approval.still_read_as(state, ROLE, first) is True
    holder["gov"] = _real_gov(_masked(tables=["finance.revenue"]))
    whole = standing_approval.reads_as_every(state, ROLE)
    holder["gov"] = _real_gov(_masked(columns=["finance.revenue.id"]))
    assert standing_approval.still_read_as(state, ROLE, whole) is False
    holder["gov"] = _real_gov(rules={1: sqlglot.parse_one("amount < 10")})
    assert standing_approval.still_read_as(state, ROLE, first) is False


def test_unstubbed_governance_reads_table_and_mask(monkeypatch):
    """standing_approval._governance not stubbed: built_surface -> role_governance ->
    govern_for_request -> narrow_governance. Only request_mask's lookup of the person's lists is
    replaced, by a real computed mask."""
    from provisa.entitlements import runtime

    state = _real_state()
    reads = standing_approval.reads_table
    found = {
        t: reads(state, ROLE, t)
        for t in ("pg.sales.orders", "pg.sales.secrets", "pg.catalog.products", "pg.catalog.prices")
    }
    assert found == {
        "pg.sales.orders": True,
        "pg.sales.secrets": False,
        "pg.catalog.products": False,
        "pg.catalog.prices": True,
    }
    first = standing_approval.reads_as_every(state, ROLE)
    assert standing_approval.still_read_as(state, ROLE, first) is True
    monkeypatch.setattr(runtime, "request_mask", lambda _s, _r: _masked(tables=["sales.orders"]))
    assert reads(state, ROLE, "pg.sales.orders") is False
    assert standing_approval.still_read_as(state, ROLE, first) is False


def test_the_meta_row_scope_is_in_the_fingerprint_of_a_table_whose_rule_reads_it(monkeypatch):
    """N8: a catalog view's row rule reads the role's meta row scope, told from gov.meta_scope and
    from no session value. A relationship removed narrows it: what was kept from the table whose
    rule reads it is no longer read the same, and a table whose rule does not read it reads as
    before."""
    from sqlglot import exp

    from provisa.transpiler.metadata_settings import in_scope

    scoped = {1: in_scope(exp.column("id"))}

    def built(scope: str) -> object:
        gov = _real_gov(rules=scoped)
        gov.meta_scope = scope
        return gov

    holder = {"gov": built("{1,2,4}")}
    monkeypatch.setattr(standing_approval, "_governance", lambda _s, _r: holder["gov"])
    state = _state()
    gov = holder["gov"]
    [orders] = [n for n, t in gov.table_map.items() if t == 1 and n.count(".") == 1]
    [prices] = [n for n, t in gov.table_map.items() if t == 4 and n.count(".") == 1]
    kept_orders = standing_approval.reads_as(state, ROLE, gov, exp.to_table(orders))
    kept_prices = standing_approval.reads_as(state, ROLE, gov, exp.to_table(prices))
    assert standing_approval.still_read_as(state, ROLE, kept_orders) is True
    holder["gov"] = built("{1,4}")
    assert standing_approval.still_read_as(state, ROLE, kept_orders) is False
    assert standing_approval.still_read_as(state, ROLE, kept_prices) is True


# -- N7: a rule loosened and restored inside one run -----------------------------------------------


async def test_a_rule_loosened_and_restored_inside_one_run_withholds_its_words(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """The rule is lifted for the read and restored before the closing words are kept: both
    fingerprints match, but each change rebuilt the model, whose version only goes up, so the
    words read under the looser rule are withheld."""
    east = sqlglot.parse_one("region = 'east'")
    desk.governance.rls_rules[2] = east
    read = mcp_tools.run_sql

    def rebuilt() -> None:
        # What every rebuild of the model does (app.next_schema_version).
        desk.state.schema_version += 1

    async def lifted_for_the_read(*args, **kwargs):
        desk.governance.rls_rules.pop(2, None)
        rebuilt()
        try:
            return await read(*args, **kwargs)
        finally:
            desk.governance.rls_rules[2] = east
            rebuilt()

    monkeypatch.setattr(mcp_tools, "run_sql", lifted_for_the_read)
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], "West order 7 is open.")
    await desk.fire()
    [said] = [a for a in await desk.kept() if a["outcome"] == approvals.SAID]
    assert said["withheld"] is True
    assert "West order 7" not in json.dumps(said)


async def test_a_rule_loosened_and_restored_while_a_writes_rows_are_read_withholds_them(
    desk,  # noqa: F811
    model,  # noqa: F811
    monkeypatch,
):
    """N7 where the rows a write touches are read and kept: the rule on sales.orders is lifted
    for that read and restored before they are kept. The fingerprints match; the model, rebuilt
    by each change, withholds the rows kept and the earlier values the agent is told."""
    from tests.unit.test_agent_approval_rows_kept import COVERS, _write

    east = sqlglot.parse_one("region = 'east'")
    desk.governance.rls_rules[1] = east
    read = mcp_tools.run_sql

    async def lifted_for_the_rows_read(*args, **kwargs):
        if "OVER" not in args[2]:
            return await read(*args, **kwargs)
        desk.governance.rls_rules.pop(1, None)
        desk.state.schema_version += 1
        try:
            return await read(*args, **kwargs)
        finally:
            desk.governance.rls_rules[1] = east
            desk.state.schema_version += 1

    monkeypatch.setattr(mcp_tools, "run_sql", lifted_for_the_rows_read)
    await desk.approve(COVERS)
    model.script([_write("UPDATE sales.orders SET status = 'closed' WHERE id = 7")], "Done.")
    await desk.say()
    [did] = await desk.kept()
    assert (did["outcome"], did["earlier"]) == ("succeeded", None)
    told = json.dumps(model.calls()[-1].messages, default=str)
    assert "earlierWithheld" in told


async def test_a_run_with_the_model_unchanged_shows_its_words(desk, model):  # noqa: F811
    """The version is compared, not just taken: a run in which nothing was rebuilt is shown."""
    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], "West order 7 is open.")
    await desk.fire()
    [said] = [a for a in await desk.kept() if a["outcome"] == approvals.SAID]
    assert (said["says"], said["withheld"]) == ("West order 7 is open.", False)


# -- N6: a trigger on a table its person's role does not read --------------------------------------


async def test_a_config_trigger_on_a_table_the_role_does_not_read_is_refused_when_it_fires(
    desk,  # noqa: F811
    model,  # noqa: F811
):
    """load_from_config writes alice's enabled agent trigger on pg.hr.salaries, which her role
    does not read; when the table changes the run is refused before it starts, and the model is
    never told the table changed."""
    from provisa.core.repositories import scheduled_trigger as repo

    desk.state.tables = [
        {"id": 5, "source_id": "pg", "schema_name": "hr", "table_name": "salaries", "columns": []}
    ]
    assert standing_approval.reads_table(desk.state, "viewer", "pg.hr.salaries") is False
    await _load(
        desk, "alice", _trigger("alice", cron=None, on_table="pg.hr.salaries", on_event="change")
    )
    await desk.approve()
    async with desk.db.acquire() as conn:
        [trigger] = await repo.on_table(conn, "pg.hr.salaries", "change")
    given = {"table": "pg.hr.salaries", "changes": [{"operation": "update", "row": {"s": SECRET}}]}
    outcome = await run_trigger(
        trigger, ORG, given=given, fired_by="change:pg.hr.salaries", due_at=datetime.now(UTC)
    )
    # A run that started would have ended otherwise: the model is given no reply to make.
    assert outcome == "refused"
    assert desk.ran == []
    assert await desk.kept() == []


async def test_a_trigger_saved_before_the_role_lost_its_table_is_refused(desk, model):  # noqa: F811
    """The role read sales.stock when the trigger was saved; every column of it is withheld now,
    so a change to it starts no run."""
    await desk.approve()
    desk.governance.visible_columns[2] = frozenset()
    record = await desk.fire()
    assert record.outcome == "refused"
    assert record.error == (
        "'alice' acting as 'viewer' does not read pg.sales.stock, so sales_desk does not run on "
        "its changes"
    )
    assert desk.ran == []
    assert await desk.kept() == []


# -- rows an earlier turn showed stay in the conversation ------------------------------------------


async def test_a_rule_tightened_between_two_turns_applies_to_reads_after_it(
    desk,  # noqa: F811
    model,  # noqa: F811
):
    """Amendment WHEN A ROW RULE TAKES EFFECT IN A CONVERSATION: turn 1 reads sales.stock, a row
    rule is then added, turn 2 acts quoting the row turn 1 showed. The rule applies to reads made
    after it; what turn 2 does with the conversation's earlier rows is shown to its person."""
    from tests.unit.test_agent_standing_approval import _act

    await desk.approve()
    model.script([("run_sql", {"sql": "SELECT * FROM sales.stock"})], "West order 7 is open.")
    await desk.say("What is open?")
    desk.governance.rls_rules[2] = sqlglot.parse_one("region = 'east'")
    model.script([_act(10)], "Reordered for west order 7.")
    await desk.say("Reorder for west order 7.")
    [did] = [a for a in await desk.kept() if a["outcome"] == approvals.SUCCEEDED]
    assert did["withheld"] is False and did["says"]
