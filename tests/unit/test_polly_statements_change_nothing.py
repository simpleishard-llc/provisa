# Copyright (c) 2026 Kenneth Stott
# Canary: a84f0d5b-6e13-4c97-b2d8-17f5c06e9a3d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No statement Polly runs changes anything (REQ-2114).

A change runs in her chat only once the person confirms it. A statement that makes one -- a write,
a definition, a call of a command that is a mutation, in any language and however deep -- is
refused by name before it runs, and she is told where the change is put to the person instead. A
read, a command that acts only on the person's own graph session, and another MCP client's call
run as before.
"""

# Requirements: REQ-2114

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from graphql import GraphQLField, GraphQLObjectType, GraphQLSchema, GraphQLString

from provisa.api.mcp import chat, statement_changes
from provisa.executor.result import QueryResult
from tests.unit.test_polly_command_changes import state  # noqa: F401  (fixture)

_REQUEST = SimpleNamespace(state=SimpleNamespace(identity=SimpleNamespace(user_id="ada")))


@pytest.fixture
def org(state):  # noqa: F811
    """The chat's stand-in with a query command that takes a relation, and the role's GraphQL
    schema offering its commands."""
    state.tracked_functions["score_orders"] = {
        "name": "score_orders",
        "description": "Scores the orders it is given.",
        "domain_id": "sales",
        "kind": "query",
        "impl_kind": "python",
        "arguments": [{"name": "orders", "type": "text", "arg_kind": "result_set"}],
        "visible_to": ["analyst"],
    }
    # A SQL expression function is always a query (core/models.py).
    state.tracked_functions["margin"] = {
        "name": "margin",
        "domain_id": "sales",
        "kind": "query",
        "impl_kind": "sql_expression",
        "arguments": [{"name": "price", "type": "numeric"}, {"name": "cost", "type": "numeric"}],
        "visible_to": ["analyst"],
    }

    def field(command: dict) -> GraphQLField:
        return GraphQLField(
            GraphQLString,
            extensions={"provisa_command": command["name"], "provisa_command_def": command},
        )

    commands = state.tracked_functions
    state.schemas = {
        "analyst": GraphQLSchema(
            query=GraphQLObjectType(
                "Query",
                {
                    "orders": GraphQLField(GraphQLString),
                    "countOrders": field(commands["count_orders"]),
                    "describe": field(commands["provisa.describe"]),
                },
            ),
            mutation=GraphQLObjectType(
                "Mutation",
                {
                    "insertOrders": GraphQLField(GraphQLString),
                    "archiveOrders": field(commands["archive_orders"]),
                    "graphClear": field(commands["provisa.graph_clear"]),
                },
            ),
        )
    }
    return state


@pytest.fixture
def ran(monkeypatch):
    """What ran: each command called and each statement that reached the pipeline."""
    from provisa.api.data import action_exec
    from provisa.pgwire import _pipeline

    seen: list = []

    async def invoke(name, args, _state, _role):
        seen.append(name)
        return [{"done": 1}], None

    async def govern(sql, *_a, **_k):
        seen.append(sql)
        return SimpleNamespace(result_shape=None)

    async def execute(*_a, **_k):
        return QueryResult(rows=[(1,)], column_names=["done"])

    monkeypatch.setattr(action_exec, "invoke_command", invoke)
    monkeypatch.setattr(_pipeline, "_govern_and_route", govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", execute)
    return seen


async def _tool(state, name: str, args: dict):  # noqa: F811
    return await chat._execute_tool(state, "analyst", name, args, scope=None, request=_REQUEST)


_ARCHIVE = "archive_orders('2026-01-31')"
_WRITES = {
    "insert": ("INSERT INTO sales.orders VALUES (1)", "INSERT"),
    "update": ("UPDATE sales.orders SET amount = 0", "UPDATE"),
    "delete": ("DELETE FROM sales.orders", "DELETE"),
    "merge": (
        "MERGE INTO sales.orders o USING sales.new n ON o.id = n.id WHEN MATCHED THEN DELETE",
        "MERGE",
    ),
    "truncate": ("TRUNCATE sales.orders", "TRUNCATE"),
    "in a with": ("WITH d AS (DELETE FROM sales.orders RETURNING *) SELECT * FROM d", "DELETE"),
    "a with leading it": (
        "WITH n AS (SELECT 1 AS a) INSERT INTO sales.o SELECT a FROM n",
        "INSERT",
    ),
    "select into": ("SELECT * INTO copied FROM sales.orders", "SELECT INTO"),
    "second of two": ("SELECT 1; DELETE FROM sales.orders", "DELETE"),
    "after one unread": ("SELECT FROM WHERE; DELETE FROM sales.orders", "DELETE"),
    "over a dropped temporary table": (
        "CREATE TEMP TABLE t AS SELECT 1 AS a; DROP TABLE t; INSERT INTO t VALUES (1)",
        "INSERT",
    ),
}
_DEFINES = {
    "create table": ("CREATE TABLE t (a int)", "CREATE TABLE"),
    "view over a write": ("CREATE VIEW v AS DELETE FROM sales.orders", "CREATE VIEW"),
    "drop": ("DROP TABLE sales.orders", "DROP TABLE"),
    "alter": ("ALTER TABLE sales.orders ADD COLUMN a int", "ALTER TABLE"),
    "copy": ("COPY sales.orders FROM '/tmp/x'", "COPY"),
    "do": ("DO $$ BEGIN DELETE FROM o; END $$", "DO"),
    "explain analyze": ("EXPLAIN ANALYZE DELETE FROM sales.orders", "EXPLAIN"),
}
_CALLS = {
    "call": f"CALL {_ARCHIVE}",
    "relation": f"SELECT * FROM {_ARCHIVE}",
    "value": f"SELECT {_ARCHIVE}",
    "joined": f"SELECT * FROM sales.orders o JOIN {_ARCHIVE} a ON true",
    "in a with": f"WITH a AS (SELECT * FROM {_ARCHIVE}) SELECT * FROM a",
    "in a subquery": f"SELECT * FROM sales.orders WHERE id IN (SELECT id FROM {_ARCHIVE})",
    "into a temporary table": f"CREATE TEMP TABLE t AS SELECT * FROM {_ARCHIVE}",
    "second of two": f"SELECT 1; SELECT * FROM {_ARCHIVE}",
    "in a query it describes": (
        "SELECT * FROM provisa.describe('SELECT * FROM archive_orders(''2026-01-31'')')"
    ),
    "in a relation it scores": (
        "SELECT * FROM score_orders('SELECT * FROM archive_orders(''2026-01-31'')')"
    ),
}


class TestSql:
    @pytest.mark.parametrize(("sql", "verb"), _WRITES.values(), ids=_WRITES)
    @pytest.mark.parametrize("tool", ["run_sql", "explain_sql"])
    async def test_a_write_is_refused_by_name(self, org, ran, tool, sql, verb):
        with pytest.raises(ValueError, match=f"^{verb} changes data") as refused:
            await _tool(org, tool, {"sql": sql})
        assert "navigate to /sql" in str(refused.value) and ran == []

    @pytest.mark.parametrize(("sql", "verb"), _DEFINES.values(), ids=_DEFINES)
    async def test_what_is_no_query_is_refused_by_name(self, org, ran, sql, verb):
        with pytest.raises(ValueError, match=f"^{verb} is no query"):
            await _tool(org, "run_sql", {"sql": sql})
        assert ran == []

    @pytest.mark.parametrize("sql", _CALLS.values(), ids=_CALLS)
    @pytest.mark.parametrize("tool", ["run_sql", "explain_sql"])
    async def test_a_command_that_changes_data_is_refused_by_name(self, org, ran, tool, sql):
        with pytest.raises(ValueError, match="archive_orders changes data") as refused:
            await _tool(org, tool, {"sql": sql})
        assert "call_command as archive_old_orders" in str(refused.value) and ran == []

    @pytest.mark.parametrize(
        ("sql", "offered"),
        [
            ("CALL provisa.remove_table('s', 'p', 'orders')", "provisa_remove_table"),
            ("SELECT * FROM provisa.refresh_mv('m')", "refresh_mv"),
            ("SELECT notify_buyer()", "notify_buyer"),
        ],
    )
    async def test_a_shipped_command_and_a_webhook_too(self, org, ran, sql, offered):
        with pytest.raises(ValueError, match=f"call_command as {offered},"):
            await _tool(org, "run_sql", {"sql": sql})
        assert ran == []

    async def test_one_not_offered_to_her_is_put_to_the_person_unrun(self, org, ran):
        org.tracked_functions["archive_orders"] = {
            **org.tracked_functions["archive_orders"],
            "language_bindings": {"mcp": {"exclude": True}},
        }
        with pytest.raises(ValueError, match="not offered to you.*navigate to /sql"):
            await _tool(org, "run_sql", {"sql": f"SELECT * FROM {_ARCHIVE}"})
        assert ran == []

    async def test_a_download_runs_no_change(self, org, ran):
        given = {"kind": "query_result", "filename": "x.csv", "format": "csv"}
        with pytest.raises(ValueError, match="archive_orders changes data"):
            await _tool(org, "offer_download", {**given, "sql": f"CALL {_ARCHIVE}"})
        assert ran == []

    @pytest.mark.parametrize(
        "sql",
        [
            "DELETE FROM sales.orders",
            "SELECT 1) a; DELETE FROM sales.orders; SELECT * FROM (SELECT 1",
            "SELECT 1; SELECT 2",
            f"SELECT * FROM {_ARCHIVE}",
        ],
    )
    async def test_the_query_a_command_reads_changes_nothing(self, org, ran, sql):
        with pytest.raises(ValueError, match="changes data|is not one"):
            await _tool(org, "call_command", {"name": "describe", "arguments": {"sql": sql}})
        assert ran == []

    @pytest.mark.parametrize(
        "condition",
        [
            f"id IN (SELECT id FROM {_ARCHIVE})",
            "EXISTS (WITH d AS (DELETE FROM sales.orders RETURNING *) SELECT 1 FROM d)",
            "1 = 1; DELETE FROM sales.orders",
        ],
    )
    async def test_a_metrics_filter_changes_nothing(self, org, ran, condition):
        given = {"metric": "revenue", "dimensions": "", "filters": condition}
        with pytest.raises(ValueError, match="changes data|is not one"):
            await _tool(org, "call_command", {"name": "query_metric", "arguments": given})
        written = condition.replace("'", "''")
        with pytest.raises(ValueError, match="changes data|is not one"):
            await _tool(
                org, "run_sql", {"sql": f"CALL provisa.query_metric('revenue', '', '{written}')"}
            )
        assert ran == []


class TestWhatStillRuns:
    @pytest.mark.parametrize(
        ("sql", "runs"),
        [
            ("SELECT 'DELETE FROM o; CALL x()' AS said", None),
            ("SELECT id AS update FROM sales.orders -- delete", None),
            ("VALUES (1)", None),
            ("(SELECT 1) UNION SELECT 2", None),
            ("SELECT * FROM count_orders()", "count_orders"),
            ("CALL count_orders()", "count_orders"),
            ("SELECT * FROM provisa.describe('SELECT 1 AS a;')", None),
            ("CALL provisa.describe('SELECT 1 AS a;')", "provisa.describe"),
            (
                "CALL provisa.query_metric('revenue', 'orders.region', 'region = ''EU''')",
                "provisa.query_metric",
            ),
            ("SELECT margin(price, cost) FROM sales.orders", None),
        ],
    )
    async def test_a_read(self, org, ran, sql, runs):
        answer = await _tool(org, "run_sql", {"sql": sql})
        assert answer["rows"] == [{"done": 1}]
        assert len(ran) == 1 and (runs is None or ran == [runs])

    @pytest.mark.parametrize(
        ("sql", "runs"),
        [
            ("CALL provisa.graph_clear()", "provisa.graph_clear"),
            # The pipeline runs a command read as a relation (_localize_inline_commands).
            (
                "SELECT * FROM provisa.graph_clear()",
                'SELECT * FROM "provisa".graph_clear()',
            ),
        ],
    )
    async def test_a_change_to_the_persons_graph_session_alone(self, org, ran, sql, runs):
        await _tool(org, "run_sql", {"sql": sql})
        assert ran == [runs]

    async def test_a_temporary_table_of_the_texts_own(self, org, ran):
        sql = (
            "CREATE TEMP TABLE t AS SELECT 1 AS a; INSERT INTO t VALUES (2); "
            "DELETE FROM t WHERE a = 1; SELECT * FROM t"
        )
        await _tool(org, "run_sql", {"sql": sql})
        assert len(ran) == 4

    async def test_sql_that_does_not_parse_is_refused_by_what_runs_it(self, org, ran):
        answer = await _tool(org, "run_sql", {"sql": "select from where"})
        assert "could not be read" in answer["sql_note"] and ran == ["select from where"]

    @pytest.mark.parametrize("sql", ["DELETE FROM sales.orders", f"CALL {_ARCHIVE}"])
    async def test_another_mcp_client(self, org, ran, sql):
        await chat.mcp_tools.run_sql(org, "analyst", sql)
        assert len(ran) == 1


class TestCypher:
    @pytest.mark.parametrize(
        ("cypher", "said"),
        [
            (f"CALL {_ARCHIVE}", "archive_orders changes data"),
            (f"CALL {_ARCHIVE} YIELD done RETURN done", "archive_orders changes data"),
            (
                f"MATCH (o:Orders) CALL {_ARCHIVE} YIELD done RETURN o, done",
                "archive_orders changes data",
            ),
            ("CREATE (n:Sales:Orders {id: 1}) RETURN n", "CREATE changes data"),
            ("MATCH (o:Orders) SET o.amount = 0", "SET changes data"),
            ("MATCH (o:Orders) DELETE o", "DELETE changes data"),
            ("MERGE (o:Orders {id: 1})", "MERGE changes data"),
        ],
    )
    async def test_a_drawing_changes_nothing(self, org, ran, cypher, said):
        with pytest.raises(ValueError, match=said):
            await _tool(org, "render_graph", {"cypher": cypher})
        assert ran == []

    @pytest.mark.parametrize("query", ["CREATE (n:Sales:Orders)", f"CALL {_ARCHIVE}"])
    async def test_the_queries_of_a_projection_change_nothing(self, org, ran, query):
        given = {"graphName": "g", "nodeQuery": query, "relationshipQuery": "MATCH (n) RETURN n"}
        with pytest.raises(ValueError, match="changes data"):
            await _tool(
                org, "call_command", {"name": "gds.graph.project.cypher", "arguments": given}
            )
        assert ran == []


def _refused(state, route: str, handed: dict) -> str | None:  # noqa: F811
    call = {"id": "c", "name": "navigate", "input": {"route": route, "state": handed}}
    return asyncio.run(chat._refused_client_calls(state, "analyst", [call], None)).get("c")


_SPARQL = "INSERT DATA { <urn:a> <urn:b> 'c' }"


class TestAPageSheOpens:
    @pytest.mark.parametrize(
        ("route", "key", "text", "said"),
        [
            ("/sql", "sql", "DELETE FROM sales.orders", "DELETE changes data"),
            ("/sql", "sql", f"CALL {_ARCHIVE}", "call_command as archive_old_orders"),
            ("/query", "query", "mutation { insertOrders }", "insertOrders changes data"),
            ("/query", "query", "mutation { archiveOrders }", "call_command as archive_old_orders"),
            (
                "/query",
                "query",
                "mutation M { ...A } fragment A on Mutation { archiveOrders }",
                "archive_orders changes data",
            ),
            (
                "/query",
                "query",
                'query Q($s: String = "DELETE FROM o") { describe(sql: $s) }',
                "DELETE changes data",
            ),
            ("/graph", "query", f"CALL {_ARCHIVE}", "call_command as archive_old_orders"),
            ("/sparql", "query", _SPARQL, "InsertData changes data"),
        ],
    )
    def test_a_change_is_not_run_on_opening(self, org, route, key, text, said):
        handed = {key: text, "autoRun": True}
        assert said in (_refused(org, route, handed) or "")
        held = {"hold": "write"} if route in ("/graph", "/sparql") else {"autoRun": False}
        assert _refused(org, route, {key: text, **held}) is None

    @pytest.mark.parametrize(
        ("route", "key", "text"),
        [
            ("/sql", "sql", "SELECT 1"),
            ("/query", "query", "query Q { orders countOrders }"),
            ("/query", "query", "mutation { graphClear }"),
            ("/graph", "query", "MATCH (o:Orders) RETURN o"),
            ("/graph", "query", "CALL gds.pageRank.stream('g')"),
            ("/sparql", "query", "SELECT ?s WHERE { ?s ?p 'INSERT DATA' }"),
        ],
    )
    def test_a_read_runs_on_opening(self, org, route, key, text):
        assert _refused(org, route, {key: text, "autoRun": True}) is None


_BY_THE_USER = [
    ("/openapi", {"openApiUrl": "POST /data/rest/sales/orders", "openApiBody": {"id": 1}}),
    ("/openapi", {"openApiUrl": "GET /data/rest/sales/orders"}),
    ("/grpc", {"grpcMethod": "InsertOrders()", "grpcBody": {"id": 1}}),
    ("/python", {"code": "provisa_client.query('DELETE FROM sales.orders')"}),
    ("/notebook", {"cells": ["%%sql\nDELETE FROM sales.orders"]}),
    ("/jsonapi", {"jsonapiUrl": "/data/jsonapi/sales/orders"}),
    ("/odata", {"odataUrl": "/data/odata/orders"}),
]


def _handed_on(route: str, handed: dict) -> dict:
    """A navigate as the browser receives it."""
    call = {"id": "c", "name": "navigate", "input": {"route": route, "state": handed}}
    prepared, note = chat._prepare_client_call(call)
    assert note is None
    return prepared


class TestAPageOnlyTheUserRuns:
    @pytest.mark.parametrize(("route", "handed"), _BY_THE_USER)
    @pytest.mark.parametrize("asked", [{"autoRun": True}, {}])
    def test_it_opens_filled_in_and_unrun_and_says_so(self, org, route, handed, asked):
        assert _refused(org, route, handed | asked) is None
        call = _handed_on(route, handed | asked)
        assert call["input"] == {"route": route, "state": handed}
        assert call["confirmation"].startswith("Nothing was run: the page is filled in")
        assert "waits for the user" in call["confirmation"]

    @pytest.mark.parametrize(
        "route", ["/python/", "/Python", "//python", "/python?x=1", "/python#x", "/%70ython"]
    )
    def test_the_route_is_read_as_the_browser_reads_it(self, route):
        call = _handed_on(route, {"code": "1", "autoRun": True})
        assert call["input"]["state"] == {"code": "1"}

    def test_a_page_added_later_does_not_run_by_itself(self):
        call = _handed_on("/added-later", {"text": "x", "autoRun": True})
        assert call["input"]["state"] == {"text": "x"}
        assert "Nothing was run" in call["confirmation"]

    @pytest.mark.parametrize("route", ["/SQL", "/sql/", "//sql", "/%73ql"])
    def test_a_statement_page_is_judged_however_its_route_is_written(self, org, route):
        handed = {"sql": "DELETE FROM sales.orders", "autoRun": True}
        assert "DELETE changes data" in (_refused(org, route, handed) or "")

    @pytest.mark.parametrize(
        ("route", "handed"),
        [
            ("/sql", {"sql": 'SELECT "id" FROM "orders"', "autoRun": True}),
            ("/query", {"query": "query Q { orders }", "autoRun": True}),
            ("/graph", {"query": "MATCH (o:Orders) RETURN o"}),
            ("/sparql", {"query": "SELECT ?s WHERE { ?s ?p ?o }"}),
            ("/tables", {"view": "erd"}),
        ],
    )
    def test_any_other_navigate_is_handed_on_as_it_is(self, route, handed):
        call = _handed_on(route, handed)
        assert call["input"] == {"route": route, "state": handed}
        assert "confirmation" not in call


_RUN = {"do": "press", "target": {"testId": "data-science-run"}}
_SEND = {"do": "press", "target": {"testId": "grpc-send-btn"}, "changes": False}
_FILL = {"do": "fill", "target": {"testId": "grpc-body"}, "value": "{}"}


class TestAPressOnAPageOnlyTheUserRuns:
    @pytest.mark.parametrize(
        ("route", "given"),
        [
            ("/python", {"state": {"code": "1", "autoRun": True}, "actions": [_RUN]}),
            ("/grpc", {"state": {"grpcMethod": "InsertOrders()"}, "actions": [_FILL, _SEND]}),
            ("/grpc", {"actions": [_FILL, _SEND]}),
        ],
    )
    def test_it_waits_for_the_users_yes(self, route, given):
        call = {"id": "c", "name": "navigate", "input": {"route": route, **given}}
        handed, _ = chat._prepare_client_call(call)
        *before, press = handed["input"]["actions"]
        assert press == {**given["actions"][-1], "changes": True}
        assert before == given["actions"][:-1]
        # The press may have run it, so the result does not say nothing was run.
        assert "confirmation" not in handed

    def test_steps_that_press_nothing_leave_it_unrun(self):
        given = {"route": "/grpc", "state": {"grpcMethod": "A()"}, "actions": [_FILL]}
        handed, _ = chat._prepare_client_call({"id": "c", "name": "navigate", "input": given})
        assert handed["input"] == given
        assert "Nothing was run" in handed["confirmation"]

    def test_a_press_on_another_page_is_as_she_sent_it(self):
        call = {"id": "c", "name": "navigate", "input": {"route": "/tables", "actions": [_RUN]}}
        assert chat._prepare_client_call(call) == (call, None)


class TestAQuestionForTheMcpExplorer:
    """REQ-2114: its agent acts on a question at once, and can ask the person nothing, so a
    question she hands it is theirs to send."""

    _ASKED = "Delete the metric revenue"

    @pytest.mark.parametrize("route", ["/explore", "/Explore/", "/explore?x=1"])
    def test_it_is_put_in_the_input_unsent_and_the_result_says_so(self, route):
        call = _handed_on(route, {"mcpQuestion": self._ASKED})
        assert call["input"]["state"] == {"mcpDraft": self._ASKED}
        assert call["confirmation"].startswith("Nothing was sent")
        assert "press Send" in call["confirmation"]

    def test_a_draft_is_left_as_she_wrote_it_and_said_to_be_unsent(self):
        call = _handed_on("/explore", {"mcpDraft": self._ASKED})
        assert call["input"]["state"] == {"mcpDraft": self._ASKED}
        assert call["confirmation"].startswith("Nothing was sent")

    def test_opening_its_connect_panel_says_nothing_of_a_question(self):
        call = _handed_on("/explore", {"mcpConnect": True})
        assert call["input"]["state"] == {"mcpConnect": True}
        assert "confirmation" not in call

    def test_a_press_there_waits_for_the_users_yes(self):
        press = {"do": "press", "target": {"role": "button", "name": "Send"}}
        given = {
            "route": "/explore",
            "state": {"mcpQuestion": self._ASKED},
            "actions": [press],
        }
        handed, _ = chat._prepare_client_call({"id": "c", "name": "navigate", "input": given})
        assert handed["input"]["state"] == {"mcpDraft": self._ASKED}
        assert handed["input"]["actions"] == [{**press, "changes": True}]
        assert "confirmation" not in handed

    async def test_a_statement_its_agent_runs_is_held_to_the_same_rule(self, org, ran):
        """The page's agent is this chat's: its run_sql refuses a change as hers does."""
        with pytest.raises(ValueError, match="DELETE changes data"):
            await _tool(org, "run_sql", {"sql": "DELETE FROM sales.orders"})
        assert ran == []

    def test_her_guidance_says_the_user_sends_it(self):
        said = " ".join(chat._SYSTEM.split())
        assert "sent to its agent at once" not in said
        assert "put in its input unsent" in said


def test_her_guidance_says_which_pages_the_user_runs():
    said = " ".join(chat._SYSTEM.split())
    assert (
        "gRPC, OpenAPI, JSON:API, OData, Python and Notebook never run what you put on them" in said
    )
    assert "come back in the navigate result" not in said
    tool = next(t for t in chat._CLIENT_TOOLS if t["name"] == "navigate")
    assert "/python and /notebook never run what you put on them" in tool["description"]


def test_her_guidance_says_where_a_write_goes():
    said = " ".join(chat._SYSTEM.split())
    assert "is never run by a tool or on opening a page" in said


class TestAGraphqlDocumentsFragments:
    def test_each_is_read_once(self, org, monkeypatch):
        looked_up: list[str] = []

        class _Counted(dict):
            def get(self, key, default=None):
                looked_up.append(key)
                return super().get(key, default)

        monkeypatch.setattr(statement_changes, "_command_fields", lambda *_a: _Counted())
        levels = 10
        document = " ".join(
            [
                "{ ...F0 ...F0 }",
                *(
                    f"fragment F{n} on Query {{ f{n} ...F{n + 1} ...F{n + 1} }}"
                    for n in range(levels)
                ),
                f"fragment F{levels} on Query {{ f{levels} }}",
            ]
        )
        statement_changes.refuse_change(org, "analyst", "graphql", document)
        assert looked_up == [f"f{n}" for n in range(levels + 1)]

    def test_a_change_in_a_nested_one_is_refused(self, org):
        document = (
            "mutation { ...A ...A } fragment A on Mutation { graphClear ...B } "
            "fragment B on Mutation { archiveOrders }"
        )
        with pytest.raises(statement_changes.ChangeNotRun, match="archive_orders changes data"):
            statement_changes.refuse_change(org, "analyst", "graphql", document)

    def test_one_that_two_operations_share_is_judged_in_each(self, org):
        document = (
            'query A($s: String = "SELECT 1") { ...F } '
            'query B($s: String = "DELETE FROM o") { ...F } '
            "fragment F on Query { describe(sql: $s) }"
        )
        with pytest.raises(statement_changes.ChangeNotRun, match="DELETE changes data"):
            statement_changes.refuse_change(org, "analyst", "graphql", document)
