# Copyright (c) 2026 Kenneth Stott
# Canary: 9c3f6a28-0e71-4b5d-8d24-61b7e0a4c9f2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's data widgets with a source of their own, and its page values (REQ-2465: ONE CHART
WIDGET, TWO SOURCES; A FILTER IS A PAGE VALUE; THE DASHBOARD IS NEVER EMPTY ON OPENING).

A number, chart or table draws a result of the contract or a view, a metric or a query it names; a
record and a graph draw an entity. A filter sets a page value, which a data widget takes as a bound
query parameter and never as text. A widget with a source is read when the page opens, with the
reader's own rights and without a call to a model, and one that is refused says so in its place.
What a page names of the model is kept: removing it says which agents draw it, and renaming it moves
the name in the layout.
"""

# Requirements: REQ-2465

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import insert

from provisa.agents import contract, widgets
from provisa.agents.chat_page import AgentTurn
from provisa.agents.contract import AgentContract, LayoutBlock, views_offered
from provisa.agents.mcp_address import ServedAgent
from provisa.api.admin import agents_admin
from provisa.api.errors import ApiError
from provisa.core.models import Agent
from provisa.core.repositories import function as function_repo
from provisa.core.repositories import integrity
from provisa.core.repositories import metric as metric_repo
from provisa.core.repositories.integrity import ObjectRef
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import entities, glossary_terms, registered_tables
from tests.unit.test_admin_deletes_need_the_domain import plane  # noqa: F401
from tests.unit.test_agents_definition import _held, _request, _save, org  # noqa: F401
from tests.unit.test_apply_writes_org_naming import db, runtime  # noqa: F401

REGION = {
    "widget": "filter",
    "parameters": {
        "name": "region",
        "label": "Region",
        "type": "choice",
        "options": ["east", "west"],
        "default": "east",
    },
}
PERIOD = {"widget": "filter", "parameters": {"name": "period", "type": "text"}}
#: A profitability page: what it opens with is drawn from the model, without a call to a model.
PROFITABILITY: list[dict[str, Any]] = [
    {"widget": "heading", "parameters": {"text": "Profitability"}},
    REGION,
    PERIOD,
    {
        "widget": "number",
        "width": "third",
        "parameters": {
            "source": {"kind": "metric", "name": "revenue"},
            "filters": {"region": "region"},
            "label": "Revenue",
        },
    },
    {
        "widget": "chart",
        "width": "half",
        "parameters": {
            "source": {"kind": "view", "name": "sales.profit_by_region"},
            "filters": {"region": "region", "period": "period"},
        },
    },
    {
        "widget": "table",
        "width": "half",
        "parameters": {
            "source": {
                "kind": "query",
                "sql": "SELECT customer, margin FROM sales.margins WHERE region = $1",
                "values": ["region"],
            }
        },
    },
    {"widget": "button", "parameters": {"label": "Why?", "target": "Why did margin fall?"}},
    {"widget": "conversation"},
]


def _agent(layout: list[dict[str, Any]], **changed: Any) -> Agent:
    return Agent.model_validate(
        {
            "name": "profitability",
            "domain_id": "sales",
            "roles": ["seller"],
            "layout": copy.deepcopy(layout),
            **changed,
        }
    )


def _blocks(layout: list[dict[str, Any]]) -> list[LayoutBlock]:
    return _agent(layout).layout


# --- what a layout may hold -----------------------------------------------------------------------


def test_a_page_of_data_widgets_holds_together_and_opens_on_its_results():
    agent = _agent(PROFITABILITY)
    # A page that draws data has a Results view, though its contract declares no result.
    assert views_offered(AgentContract(), agent.layout, []) == ["results", "chat"]
    assert widgets.opening_values(agent.layout) == {"region": "east", "period": None}


_VIEW = {"kind": "view", "name": "sales.profit_by_region"}


def _with(block: dict[str, Any]) -> list[dict[str, Any]]:
    return [REGION, block]


def _source(**source: Any) -> dict[str, Any]:
    return {"widget": "table", "parameters": {"source": source}}


@pytest.mark.parametrize(
    ("layout", "reason"),
    [
        (_with({"widget": "table"}), r"\(table\) needs its 'result' or its 'source'"),
        (_with(_source(kind="view")), r"source that is none"),
        (_with(_source(kind="view", name="v", sql="SELECT 1")), "holds no SQL"),
        (_with(_source(kind="query", name="v")), "is its SQL and names nothing"),
        (_with(_source(kind="view", name="v", by=["region"])), "only a metric"),
        (
            _with({"widget": "record", "parameters": {"source": {"kind": "view", "name": "v"}}}),
            r"\(record\) draws a source of kind entity, and not view",
        ),
        (
            _with(
                {"widget": "chart", "parameters": {"result": "sales", "filters": {"r": "region"}}}
            ),
            "filters are a source's",
        ),
        (
            _with(
                {
                    "widget": "table",
                    "parameters": {"source": {"kind": "view", "name": "v"}, "filters": {"r": "x"}},
                }
            ),
            "names the page value 'x', which no filter of the page sets",
        ),
        (
            _with(
                {
                    "widget": "graph",
                    "parameters": {"source": {"kind": "entity", "name": "c"}, "key": "who"},
                }
            ),
            "page value 'who'",
        ),
        ([REGION, REGION], "page value region in more than one filter"),
        (
            [{"widget": "filter", "parameters": {"name": "Region"}}],
            "'Region', which must be snake_case",
        ),
        (
            [{"widget": "filter", "parameters": {"name": "r", "type": "choice"}}],
            r"\(filter\) needs its options",
        ),
        (
            [{"widget": "filter", "parameters": {"name": "r", "type": "number", "default": "x"}}],
            "'default' takes a number",
        ),
        (
            _with(_source(kind="query", sql="SELECT 1 WHERE a = $2", values=["region"])),
            r"binds 1 page values, and its query's placeholders are \$2",
        ),
        (_with(_source(kind="query", sql="DELETE FROM t")), "one statement that reads"),
        (
            [PERIOD, _source(kind="query", sql="SELECT 1 WHERE p = $1", values=["period"])],
            "binds the page value 'period', which has no default",
        ),
        (
            [{"widget": "button", "parameters": {"label": "Go", "does": "fly", "target": "x"}}],
            "parameter 'does' takes one of",
        ),
        (
            [
                {
                    "widget": "button",
                    "parameters": {"label": "Go", "does": "open", "target": "x.com"},
                }
            ],
            "an address that starts with one /",
        ),
        (
            [
                {
                    "widget": "button",
                    "parameters": {"label": "Go", "does": "open", "target": "//x.com/a"},
                }
            ],
            "an address that starts with one /",
        ),
    ],
)
def test_a_layout_whose_data_cannot_be_drawn_is_refused_saying_why(layout, reason):
    with pytest.raises(ValidationError, match=reason):
        _agent(layout, contract={"results": [{"name": "sales", "type": "rows"}]})


def test_a_result_may_open_on_a_source():
    """REQ-2465: the source is drawn until an update of the results gives the result."""
    block = {"widget": "table", "parameters": {"result": "sales", "source": _VIEW}}
    agent = _agent(_with(block), contract={"results": [{"name": "sales", "type": "rows"}]})
    assert widgets.opening_source(agent.layout, "sales") == widgets.source_of(agent.layout[-1])
    assert widgets.opening_source(agent.layout, "other") is None


def test_the_page_it_was_read_from_can_be_saved_again():
    """describe_page writes each block with every parameter of its widget, those left unset too."""
    page = contract.describe_page(
        AgentContract(), [], _blocks(PROFITABILITY), [], ["sales"], {}, {}
    )
    assert _agent(page["layout"]).layout == _blocks(page["layout"])


# --- what a widget runs ---------------------------------------------------------------------------


def test_a_page_value_is_bound_as_a_parameter_and_never_written_into_the_query():
    layout = _blocks(PROFITABILITY)
    number, chart, table = layout[3], layout[4], layout[5]
    values = widgets.values_in_force(layout, {"region": "west", "period": "2026-Q3"})
    ran = widgets.statement(chart, values)
    assert ran.sql == (
        'SELECT * FROM "sales"."profit_by_region" WHERE "region" = $1 AND "period" = $2'
    )
    assert ran.params == ["west", "2026-Q3"]
    assert "west" not in ran.sql
    assert widgets.statement(number, values).sql == (
        'SELECT value FROM "metrics"."revenue" WHERE "region" = $1'
    )
    kept = widgets.statement(table, values)
    assert (kept.sql, kept.params) == (layout[5].parameters["source"]["sql"], ["west"])


def test_a_page_value_left_empty_narrows_nothing():
    layout = _blocks(PROFITABILITY)
    opening = widgets.values_in_force(layout, {})
    ran = widgets.statement(layout[4], opening)
    assert (ran.sql, ran.params) == (
        'SELECT * FROM "sales"."profit_by_region" WHERE "region" = $1',
        ["east"],
    )


def test_a_metric_is_read_by_its_dimensions():
    layout = _blocks([REGION, _source(kind="metric", name="revenue", by=["region", "month"])])
    ran = widgets.statement(layout[1], widgets.values_in_force(layout, {}))
    assert ran.sql == 'SELECT "region", "month", value FROM "metrics"."revenue"'


@pytest.mark.parametrize(
    ("given", "reason"),
    [
        ({"colour": "red"}, "no value 'colour'; its values are region, period"),
        ({"region": "north"}, "'region' takes one of 'east', 'west'"),
        ({"period": 4}, "'period' takes text"),
        ({"region": None}, "'region' is bound in a query of the page, and needs a value"),
    ],
)
def test_a_page_value_is_held_to_its_filter(given, reason):
    with pytest.raises(ValueError, match=reason):
        widgets.values_in_force(_blocks(PROFITABILITY), given)


# --- what a page names is kept --------------------------------------------------------------------


async def _view(store) -> None:
    async with store.acquire() as conn:
        await conn.execute_core(
            insert(registered_tables).values(
                source_id="pg",
                domain_id="sales",
                schema_name="public",
                table_name="profit_by_region",
                view_sql="SELECT id, amount FROM orders",
            )
        )


def _page_of_the_model() -> list[dict[str, Any]]:
    """A page that names what the plane holds: the metric revenue, a view, and a command."""
    return [
        REGION,
        {"widget": "number", "parameters": {"source": {"kind": "metric", "name": "revenue"}}},
        {
            "widget": "chart",
            "parameters": {
                "source": {"kind": "view", "name": "sales.profit_by_region"},
                "filters": {"region": "region"},
            },
        },
        {
            "widget": "table",
            "parameters": {
                "source": {"kind": "query", "sql": "SELECT region, value FROM metrics.billed"}
            },
        },
        {
            "widget": "button",
            "parameters": {"label": "Run", "does": "command", "target": "of_sales"},
        },
    ]


@pytest.mark.parametrize(
    ("block", "kind", "name"),
    [
        (
            {"widget": "number", "parameters": {"source": {"kind": "metric", "name": "profit"}}},
            "metric",
            "profit",
        ),
        (
            {"widget": "table", "parameters": {"source": {"kind": "view", "name": "orders_view"}}},
            "view",
            "orders_view",
        ),
        (
            {
                "widget": "record",
                "parameters": {"source": {"kind": "entity", "name": "customer"}, "key": "region"},
            },
            "entity",
            "customer",
        ),
        (
            {
                "widget": "button",
                "parameters": {"label": "Go", "does": "command", "target": "nope"},
            },
            "command",
            "nope",
        ),
    ],
)
async def test_a_page_that_names_what_does_not_exist_is_refused_by_name(org, block, kind, name):  # noqa: F811
    with pytest.raises(ApiError) as refused:
        await _save("sales_steward", layout=[REGION, block])
    assert (refused.value.code, refused.value.params["kind"]) == ("agents.unknown_reference", kind)
    assert name in str(refused.value)


@pytest.mark.parametrize(
    ("kind", "key"),
    [("metric", "revenue"), ("metric", "billed"), ("command", "of_sales"), ("webhook", "of_sales")],
)
async def test_removing_what_its_page_draws_says_which_agents_draw_it(org, kind, key):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    async with org.acquire() as conn:
        blocking = await integrity.guard(conn, ObjectRef(kind, key))
    assert ObjectRef("agent", "sales_desk") in [d.ref for d in blocking]


async def test_removing_a_view_its_page_draws_says_which_agents_draw_it(org):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    held = await _held(org)
    assert held is not None
    async with org.acquire() as conn:
        view_id = (
            (
                await conn.execute_core(
                    registered_tables.select().where(
                        registered_tables.c.table_name == "profit_by_region"
                    )
                )
            )
            .one()
            .id
        )
        blocking = await integrity.guard(conn, ObjectRef("table", view_id))
    assert ObjectRef("agent", "sales_desk") in [d.ref for d in blocking]


async def test_deleting_a_metric_its_page_draws_is_refused_naming_the_agent(org):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    async with org.acquire() as conn:
        with pytest.raises(metric_repo.MetricDeleteRefused, match="sales_desk"):
            await metric_repo.delete(conn, "revenue")
        with pytest.raises(function_repo.CommandDeleteRefused, match="sales_desk"):
            await function_repo.delete_function(conn, "of_sales")


async def _entity(store) -> int:
    """The entity customer, of a term of its own; the term's id."""
    async with store.acquire() as conn:
        term = (
            await conn.execute_core(
                insert(glossary_terms).values(name="customer").returning(glossary_terms.c.id)
            )
        ).scalar_one()
        await conn.execute_core(insert(entities).values(name="customer", term_id=term))
    return term


async def test_removing_an_entity_its_page_draws_or_its_term_says_which_agents_draw_it(org):  # noqa: F811
    term = await _entity(org)
    record = {
        "widget": "record",
        "parameters": {"source": {"kind": "entity", "name": "customer"}, "key": "region"},
    }
    await _save("sales_steward", layout=[REGION, record])
    async with org.acquire() as conn:
        for ref in (ObjectRef("entity", "customer"), ObjectRef("glossary_term", term)):
            blocking = await integrity.guard(conn, ref)
            assert ObjectRef("agent", "sales_desk") in [d.ref for d in blocking], ref


async def test_renaming_a_view_its_page_draws_moves_the_name_in_its_layout(org):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    async with org.acquire() as conn:
        view_id = (
            (
                await conn.execute_core(
                    registered_tables.select().where(
                        registered_tables.c.table_name == "profit_by_region"
                    )
                )
            )
            .one()
            .id
        )
        async with conn.transaction():
            await table_repo.update_values(conn, view_id, {"alias": "margin_by_region"})
    held = await _held(org)
    assert held is not None
    assert held["layout"][2]["parameters"]["source"]["name"] == "sales.margin_by_region"


async def test_renaming_a_command_its_buttons_run_moves_the_name_in_its_layout(org):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    async with org.acquire() as conn:
        async with conn.transaction():
            await integrity.rekey(conn, "command", "of_sales", "best_sellers")
    held = await _held(org)
    assert held is not None
    assert held["layout"][4]["parameters"]["target"] == "best_sellers"
    # What else it holds is as it was.
    stored = [b.model_dump() for b in _agent(_page_of_the_model()).layout]
    assert held["layout"][:4] == stored[:4]


@pytest.mark.parametrize(
    ("kind", "block", "old", "new"),
    [
        ("metric", 1, "revenue", "turnover"),
        ("table", 2, "sales.profit_by_region", "sales.margin_by_region"),
        ("command", 4, "of_sales", "best_sellers"),
    ],
)
def test_a_rename_moves_each_name_the_layout_holds_of_it(kind, block, old, new):
    """What the reference registry writes when it moves a name (integrity.rekey, Match.LAYOUT)."""
    layout = [b.model_dump() for b in _agent(_page_of_the_model()).layout]
    assert old in contract.named(layout, kind)
    moved = contract.renamed(layout, kind, old, new)
    assert (old in contract.named(moved, kind), new in contract.named(moved, kind)) == (False, True)
    assert [b for i, b in enumerate(moved) if i != block] == [
        b for i, b in enumerate(layout) if i != block
    ]


# --- what the page reads, as the reader -----------------------------------------------------------


class _Ran:
    """What run_sql was asked, and what it answers."""

    def __init__(self, refusal: Exception | None = None) -> None:
        self.asked: list[tuple[str, str, list[Any] | None]] = []
        self.refusal = refusal

    async def __call__(self, state, role, sql, limit=None, offset=0, *, params=None, **_):
        self.asked.append((role, sql, params))
        if self.refusal is not None:
            raise self.refusal
        return {
            "columns": ["region", "value"],
            "rows": [{"region": "east", "value": 12}],
            "row_count": 1,
            "total_rows": 1,
            "truncated": False,
        }


@pytest.fixture
def ran(monkeypatch) -> _Ran:
    asked = _Ran()
    monkeypatch.setattr("provisa.api.mcp.tools.run_sql", asked)
    return asked


async def _rows(at: int, role: str = "seller", **values: Any) -> dict[str, Any]:
    body = agents_admin.WidgetRowsBody(values=values)
    return await agents_admin.widget_rows(_request(role), "sales_desk", at, body)


async def test_a_widget_with_a_source_reads_it_as_the_reader_with_its_values_bound(org, ran):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    read = await _rows(2, region="west")
    assert ran.asked == [
        ("seller", 'SELECT * FROM "sales"."profit_by_region" WHERE "region" = $1', ["west"])
    ]
    assert read["columns"] == ["region", "value"]
    assert read["rows"] == [{"region": "east", "value": 12}]
    assert (read["total_rows"], read["truncated"]) == (1, False)
    assert read["at"]  # when its data is from
    # The reader may see queries (query_development), and is shown the one that was run.
    assert read["statement"] == ran.asked[0][1]
    # Opened with no value given, the filter's default.
    await _rows(1)
    assert ran.asked[1] == ("seller", 'SELECT value FROM "metrics"."revenue"', [])


async def test_a_refused_widget_says_so_in_its_place(org, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        "provisa.api.mcp.tools.run_sql", _Ran(PermissionError("no read of profit_by_region"))
    )
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    with pytest.raises(ApiError) as refused:
        await _rows(2)
    assert (refused.value.status_code, refused.value.code) == (403, "agents.widget_refused")
    assert "profit_by_region" in str(refused.value)


@pytest.mark.parametrize(
    ("at", "values", "code"),
    [
        (2, {"region": "north"}, "agents.value_refused"),
        (0, {}, "agents.no_source"),
        (9, {}, "agents.no_widget"),
    ],
)
async def test_what_is_no_read_of_a_source_is_refused_by_name(org, ran, at, values, code):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    with pytest.raises(ApiError) as refused:
        await _rows(at, **values)
    assert refused.value.code == code
    assert ran.asked == []


async def test_a_role_not_entitled_to_the_agent_reads_none_of_its_widgets(org, ran):  # noqa: F811
    await _view(org)
    await _save("sales_steward", layout=_page_of_the_model())
    with pytest.raises(ApiError) as refused:
        await _rows(2, role="outsider")
    assert refused.value.code == "agents.not_found"
    assert ran.asked == []


# --- what the agent is told, and how a message changes the page -----------------------------------


def _turn(values: dict[str, Any] | None = None) -> AgentTurn:
    agent = _agent(PROFITABILITY, chat_page=True).model_dump()
    served = ServedAgent(agent=agent, domains=("sales",), commands=(), settings={})
    return AgentTurn(served, None, values)


def test_the_agent_is_told_the_page_values_with_each_message():
    told = _turn({"region": "west", "period": None}).instructions("RULES")
    assert "PAGE VALUES" in told
    assert '"region": "west"' in told


def test_update_results_takes_new_page_values_and_keeps_them_in_the_version():
    turn = _turn({"region": "east", "period": None})
    tool = next(t for t in turn.tools() if t["name"] == "update_results")
    properties = tool["input_schema"]["properties"]
    assert set(properties["values"]["properties"]) == {"region", "period"}
    # A page of data widgets alone has no result of the contract to give.
    assert "results" not in tool["input_schema"]["required"]
    made = turn.updated(
        {"shows": "Profitability, west", "changed": "West", "values": {"region": "west"}},
        [],
        "nudge",
        with_queries=True,
    )
    assert made["values"] == {"region": "west", "period": None}
    assert made["now"]["values"] == made["values"]
    assert made["results"] == {}
    with pytest.raises(ValueError, match="'region' takes one of"):
        turn.updated(
            {"shows": "x", "changed": "y", "values": {"region": "north"}},
            [],
            "nudge",
            with_queries=True,
        )


# --- adding an answer to the page -----------------------------------------------------------------

BY_REGION = "SELECT region, total FROM sales.orders"
OPENING = {"kind": "query", "sql": BY_REGION, "values": [], "name": "", "by": []}


def _pin(widget: str = "table", **changed: Any) -> agents_admin.PinBody:
    given = {"sql": BY_REGION, "question": "How do the regions compare?", **changed}
    return agents_admin.PinBody(widget=widget, **given)


async def _added(store: Any, pin: agents_admin.PinBody) -> dict[str, Any]:
    await agents_admin.pin_answer(_request("sales_steward"), "sales_desk", pin)
    held = await _held(store)
    assert held is not None
    return held


async def test_an_answer_is_added_to_the_page_by_whoever_may_change_the_agent(org):  # noqa: F811
    await _save("sales_steward")
    with pytest.raises(ApiError):
        await agents_admin.pin_answer(_request("seller"), "sales_desk", _pin())
    # One of another domain is answered as one that does not exist.
    with pytest.raises(ApiError) as absent:
        await agents_admin.pin_answer(_request("finance_steward"), "sales_desk", _pin())
    assert (absent.value.code, absent.value.params) == ("agents.not_found", {"name": "sales_desk"})
    with pytest.raises(ApiError) as refused:
        await agents_admin.pin_answer(_request("sales_steward"), "ask_your_data", _pin())
    assert refused.value.code == "agents.not_found"


async def test_an_added_answer_is_a_result_that_opens_on_its_query(org):  # noqa: F811
    await _save("sales_steward")
    held = await _added(org, _pin("chart"))
    # It answered in text and still does: what its callers are given only gains a result.
    assert [(r["name"], r["type"]) for r in held["contract"]["results"]] == [
        ("answer", "text"),
        ("orders", "rows"),
    ]
    assert "How do the regions compare?" in held["contract"]["results"][1]["description"]
    # An agent with no layout of its own keeps its plain page, the answer with its other results.
    assert [b["widget"] for b in held["layout"]] == [
        "question_box",
        "text",
        "chart",
        "conversation",
    ]
    assert held["layout"][2]["parameters"] == {"result": "orders", "source": OPENING}


async def test_a_query_added_twice_is_one_result_drawn_twice(org):  # noqa: F811
    await _save("sales_steward")
    await _added(org, _pin("table"))
    held = await _added(org, _pin("chart"))
    assert [r["name"] for r in held["contract"]["results"]] == ["answer", "orders"]
    drawn = [b for b in held["layout"] if b["parameters"].get("result") == "orders"]
    assert [b["widget"] for b in drawn] == ["table", "chart"]
    # Another query of the same table is another result.
    held = await _added(org, _pin(sql="SELECT count(*) AS n FROM sales.orders"))
    assert [r["name"] for r in held["contract"]["results"]] == ["answer", "orders", "orders_2"]


async def test_an_answer_that_is_a_result_already_is_drawn_and_declares_nothing(org):  # noqa: F811
    results = [{"name": "margins", "type": "rows"}]
    layout = [{"widget": "question_box"}, {"widget": "table", "parameters": {"result": "margins"}}]
    await _save("sales_steward", contract={"results": results}, layout=layout)
    held = await _added(org, _pin("chart", result="margins"))
    assert [r["name"] for r in held["contract"]["results"]] == ["margins"]
    assert held["layout"][-1]["widget"] == "chart"
    assert held["layout"][-1]["parameters"] == {"result": "margins"}


async def test_an_answer_that_cannot_be_added_says_why(org):  # noqa: F811
    await _save("sales_steward")
    for pin in (_pin(sql="DELETE FROM sales.orders"), _pin(result="no_such")):
        with pytest.raises(ApiError) as refused:
            await agents_admin.pin_answer(_request("sales_steward"), "sales_desk", pin)
        assert refused.value.code == "agents.invalid"
    held = await _held(org)
    assert held is not None and held["layout"] == []


async def test_an_added_answer_is_changed_by_a_message_with_the_others(org):  # noqa: F811
    await _save("sales_steward")
    held = await _added(org, _pin())
    turn = AgentTurn(ServedAgent(agent=held, domains=("sales",), commands=(), settings={}))
    tool = next(t for t in turn.tools() if t["name"] == "update_results")
    assert tool["input_schema"]["properties"]["results"]["required"] == ["answer", "orders"]
    told = turn.instructions("RULES")
    assert "- orders (rows)" in told
    assert BY_REGION in told


@pytest.mark.parametrize(
    ("sql", "taken", "name"),
    [
        ('SELECT * FROM "Sales"."Order Lines"', set(), "order_lines"),
        ("SELECT * FROM sales.orders", {"orders", "orders_2"}, "orders_3"),
        ("SELECT 1 AS one", set(), "rows"),
        ('SELECT * FROM "2026"', {"rows"}, "rows_2"),
    ],
)
def test_a_result_is_called_by_the_table_its_query_reads(sql, taken, name):
    assert widgets.result_name(sql, taken) == name


def test_the_data_widgets_are_on_the_one_list():
    names = {w.name for w in contract.WIDGETS}
    assert {"number", "record", "graph", "filter", "button", "chart", "table"} <= names
