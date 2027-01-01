# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e9a41-5d3b-4f8e-a1c6-0b9d8e2f4a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly tags the columns of the terms she judges technical (REQ-1387, REQ-1838, REQ-2208).

A maintainer asked Polly "for all terms that you considered technical add a technical tag to the
columns they are grounded to". She ran run_sql on information_schema.tables, which is refused
(V006: not a registered table), her next round answered nothing, and the turn ended "The model
returned no answer. These tool calls failed: run_sql ...". Here a stub model drives the chat's
tool loop: a refused call is followed by a reply, the prompt steers catalog reads to the catalog
tools and the ontology schema, and the tagging flow proposes the technical tag on each column a
judged term is grounded to.
"""

# Requirements: REQ-1387, REQ-1838, REQ-2208

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from provisa.api.mcp import chat, polly_pages
from provisa.api.mcp import tools as mcp_tools
from provisa.api.mcp.prompt_guide import whole
from tests.polly_people import APP, whole_prompt
from tests.unit.test_mcp_chat import _block, _FakeStream, _state, _with_usage

_REFUSAL = "Relation 'information_schema.tables' is not a registered table"

# The org's terms and the columns each is grounded to (ontology._term_refs).
_TERMS = [
    {"id": 1, "name": "customer email", "status": "approved", "grounding": "grounded"},
    {"id": 2, "name": "etl batch id", "status": "draft", "grounding": "grounded"},
    {"id": 3, "name": "row hash", "status": "draft", "grounding": "grounded"},
]
_REFS = [
    {
        "term_id": 1,
        "table_id": 10,
        "column_name": "email",
        "schema_name": "shop",
        "table_name": "customers",
    },
    {
        "term_id": 2,
        "table_id": 10,
        "column_name": "etl_batch_id",
        "schema_name": "shop",
        "table_name": "customers",
    },
    {
        "term_id": 2,
        "table_id": 11,
        "column_name": "etl_batch_id",
        "schema_name": "shop",
        "table_name": "orders",
    },
    {
        "term_id": 3,
        "table_id": 11,
        "column_name": "row_hash",
        "schema_name": "shop",
        "table_name": "orders",
    },
]
_TECHNICAL_TERMS = {2, 3}  # the stub model's judgment


@pytest.fixture(autouse=True)
def _a_configured_vendor_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")


Reply = SimpleNamespace | Callable[[list[Any]], SimpleNamespace]


class _ScriptedMessages:
    """client.messages: each round's reply is the next in the script, or computed from the
    conversation the round is sent (a stub model that reads its tool results)."""

    def __init__(self, script: list[Reply]):
        self._script = list(script)
        self.calls: list[dict] = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        reply = self._script.pop(0)
        return _FakeStream(_with_usage(reply(kwargs["messages"]) if callable(reply) else reply))


def _install(monkeypatch, script: list[Reply]) -> _ScriptedMessages:
    messages = _ScriptedMessages(script)

    import anthropic

    monkeypatch.setattr(
        anthropic, "AsyncAnthropic", lambda *_a, **_k: SimpleNamespace(messages=messages)
    )
    return messages


def _calls(*calls: tuple[str, str, dict]) -> SimpleNamespace:
    return SimpleNamespace(
        content=[_block(type="tool_use", id=i, name=n, input=a) for i, n, a in calls],
        stop_reason="tool_use",
    )


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(content=[_block(type="text", text=text)], stop_reason="end_turn")


def _tool_results(messages: list[Any]) -> list[dict]:
    """The tool results of the conversation's last user turn, as the model is sent them."""
    content = messages[-1]["content"]
    return [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]


def _request():
    return SimpleNamespace(app=APP, state=SimpleNamespace(active_org_id="acme"))


async def _turn(convo: list[dict]) -> list[dict]:
    return [ev async for ev in chat.run_chat(_state(), "analyst", convo, request=_request())]


@pytest.fixture
def ran_sql(monkeypatch) -> list[str]:
    """run_sql's statements: information_schema refused as the pipeline refuses it (V006), the
    ontology's term refs answered with _REFS."""
    ran: list[str] = []

    async def _run_sql(_state, _role, sql, limit=None, offset=0, **_k):
        ran.append(sql)
        if "information_schema" in sql:
            raise ValueError(_REFUSAL)
        # run_sql quotes each identifier before the statement runs
        assert '"ontology"."_term_refs"' in sql
        # run_sql's answer is mcp_tools.capped_rows' shape: rows with row_count, total_rows and
        # truncated (REQ-2434 reads the counts for the call's end).
        return mcp_tools.capped_rows(_REFS, len(_REFS))

    monkeypatch.setattr(mcp_tools, "run_sql", _run_sql)
    return ran


@pytest.mark.asyncio
async def test_a_refused_call_is_followed_by_a_reply(monkeypatch, ran_sql):
    """The refusal reaches the model as its tool result; a blank round after it is asked once to
    reply, and the reply is the turn's answer -- not "The model returned no answer"."""
    messages = _install(
        monkeypatch,
        [
            _calls(("t1", "run_sql", {"sql": "SELECT * FROM information_schema.tables"})),
            _text(""),
            _text("I could not read information_schema: run_sql refuses it (V006)."),
        ],
    )
    events = await _turn([{"role": "user", "content": "list the tables"}])

    [refused] = _tool_results(messages.calls[1]["messages"])
    assert refused["is_error"] is True
    assert _REFUSAL in refused["content"]
    asked = messages.calls[2]["messages"][-1]
    # REQ-1838/2114: when tool calls failed the nudge names them; it still starts with the prefix.
    assert asked["role"] == "user"
    nudge_text = asked["content"][-1]["text"]
    assert nudge_text.startswith(chat._ANSWER_NOW_PREFIX)
    assert [e["text"] for e in events if e["type"] == "text"] == [
        "I could not read information_schema: run_sql refuses it (V006)."
    ]


@pytest.mark.asyncio
async def test_a_refused_call_then_another_tool_answers(monkeypatch, ran_sql):
    """After the refusal the model tries another tool in the same turn, and answers from it."""
    monkeypatch.setattr(mcp_tools, "list_glossary_terms", lambda *_a, **_k: _awaitable(_TERMS))
    messages = _install(
        monkeypatch,
        [
            _calls(("t1", "run_sql", {"sql": "SELECT * FROM information_schema.columns"})),
            _calls(("t2", "list_glossary_terms", {})),
            _text("There are 3 terms."),
        ],
    )
    events = await _turn([{"role": "user", "content": "how many terms?"}])

    [listed] = _tool_results(messages.calls[2]["messages"])
    assert listed["is_error"] is False
    assert [t["id"] for t in json.loads(listed["content"])] == [1, 2, 3]
    assert [(e["name"], e["is_error"]) for e in events if e["type"] == "tool_result"] == [
        ("run_sql", True),
        ("list_glossary_terms", False),
    ]
    assert [e["text"] for e in events if e["type"] == "text"] == ["There are 3 terms."]


@pytest.mark.asyncio
async def test_a_second_blank_round_says_what_failed(monkeypatch, ran_sql):
    """Asked once to reply and blank again, the turn ends naming the failed call and its error."""
    _install(
        monkeypatch,
        [
            _calls(("t1", "run_sql", {"sql": "SELECT * FROM information_schema.tables"})),
            _text(""),
            _text(""),
        ],
    )
    events = await _turn([{"role": "user", "content": "list the tables"}])
    assert [e["text"] for e in events if e["type"] == "text"] == [
        f"\n\n(The model returned no answer. These tool calls failed:\n- run_sql: Error: {_REFUSAL})"
    ]


def test_catalog_reads_are_steered_away_from_information_schema():
    """The prompt and run_sql's description name the catalog tools and the ontology schema for
    terms, groundings and columns, and say information_schema is not there."""
    system = whole_prompt()
    for said in (polly_pages.CATALOG_READS, polly_pages.TECHNICAL_TAGS):
        assert whole(said) in system
    assert "there is no information_schema" in polly_pages.CATALOG_READS
    for tool in ("list_schemas", "list_tables", "describe_table", "list_glossary_terms"):
        assert tool in polly_pages.CATALOG_READS
    assert "ontology._term_refs" in polly_pages.CATALOG_READS
    assert "column:<table_id>:<column_name>" in polly_pages.CATALOG_READS
    run_sql = next(t for t in chat._TOOLS if t["name"] == "run_sql")
    assert "there is no information_schema" in run_sql["description"]
    assert "ontology._term_refs" in run_sql["description"]
    terms = next(t for t in chat._TOOLS if t["name"] == "list_glossary_terms")
    assert "ontology._term_refs" in terms["description"]


def test_the_technical_tag_flow_is_confirm_then_assign_each_column():
    flow = polly_pages.TECHNICAL_TAGS
    assert "present_choice" in flow
    assert "assign_tag" in flow
    assert "tag_id 'technical'" in flow
    assert "object_kind 'column'" in flow


def _judge_and_confirm(messages: list[Any]) -> SimpleNamespace:
    """The stub model reads the term refs run_sql returned and asks to confirm its judgment."""
    [refs] = _tool_results(messages)
    rows = json.loads(refs["content"])["rows"]
    names = {t["id"]: t["name"] for t in _TERMS}
    listed = "; ".join(
        f"{names[tid]}: "
        + ", ".join(f"{r['table_name']}.{r['column_name']}" for r in rows if r["term_id"] == tid)
        for tid in sorted(_TECHNICAL_TERMS)
    )
    return _calls(
        (
            "c1",
            "present_choice",
            {"question": f"Tag these technical? {listed}", "mode": "yes_no"},
        )
    )


def _tag_each_column(refs: list[dict]) -> Callable[[list[Any]], SimpleNamespace]:
    def reply(messages: list[Any]) -> SimpleNamespace:
        [answer] = _tool_results(messages)
        assert json.loads(answer["content"]) == {"selected": True}
        return _calls(
            *(
                (
                    f"a{i}",
                    "assign_tag",
                    {
                        "object_kind": "column",
                        "object_key": f"column:{r['table_id']}:{r['column_name']}",
                        "tag_id": "technical",
                    },
                )
                for i, r in enumerate(refs)
                if r["term_id"] in _TECHNICAL_TERMS
            )
        )

    return reply


async def _awaitable(value):
    return value


@pytest.mark.asyncio
async def test_tagging_technical_terms_proposes_the_tag_on_each_grounded_column(
    monkeypatch, ran_sql
):
    """The maintainer's request, end to end: terms and their grounded columns read through the
    catalog tools and the ontology schema, the judged list confirmed, the technical tag proposed
    on each grounded column (assign_tag, handed to the browser as the form's assignTag), and what
    was tagged reported."""
    monkeypatch.setattr(mcp_tools, "list_glossary_terms", lambda *_a, **_k: _awaitable(_TERMS))
    report = (
        "Tagged technical: customers.etl_batch_id, orders.etl_batch_id (etl batch id), "
        "orders.row_hash (row hash)."
    )
    _install(
        monkeypatch,
        [
            _calls(("t1", "run_sql", {"sql": "SELECT * FROM information_schema.columns"})),
            _calls(("t2", "list_glossary_terms", {})),
            _calls(
                (
                    "t3",
                    "run_sql",
                    {
                        "sql": "SELECT term_id, table_id, column_name, schema_name, table_name "
                        "FROM ontology._term_refs"
                    },
                )
            ),
            _judge_and_confirm,
            _tag_each_column(_REFS),
            _text(report),
        ],
    )
    question = {
        "role": "user",
        "content": "for all terms that you considered technical add a technical tag to the "
        "columns they are grounded to",
    }

    # The turn reads, then pauses on the confirmation.
    first = await _turn([question])
    assert [(e["name"], e["is_error"]) for e in first if e["type"] == "tool_result"] == [
        ("run_sql", True),
        ("list_glossary_terms", False),
        ("run_sql", False),
    ]
    assert ran_sql[1].endswith('FROM "ontology"."_term_refs"')
    [confirm] = [e for e in first if e["type"] == "awaiting_client_tools"]
    [choice] = confirm["pending"]
    assert choice["name"] == "present_choice"
    assert choice["input"]["question"] == (
        "Tag these technical? etl batch id: customers.etl_batch_id, orders.etl_batch_id; "
        "row hash: orders.row_hash"
    )

    # The user says yes: each grounded column of a judged term gets one assign_tag proposal.
    resumed = [
        question,
        *confirm["prior_messages"],
        {"role": "assistant", "content": confirm["assistant_content"]},
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "c1",
                    "content": json.dumps({"selected": True}),
                }
            ],
        },
    ]
    second = await _turn(resumed)
    [proposals] = [e for e in second if e["type"] == "awaiting_client_tools"]
    assert [p["name"] for p in proposals["pending"]] == ["admin_mutation"] * 3
    assert [p["input"]["variables"]["input"] for p in proposals["pending"]] == [
        {"tagId": "technical", "objectType": "column", "tableId": 10, "columnName": "etl_batch_id"},
        {"tagId": "technical", "objectType": "column", "tableId": 11, "columnName": "etl_batch_id"},
        {"tagId": "technical", "objectType": "column", "tableId": 11, "columnName": "row_hash"},
    ]
    assert all("assignTag" in p["input"]["mutation"] for p in proposals["pending"])

    # The user confirms each; the turn reports what was tagged.
    confirmed = [
        *resumed,
        {"role": "assistant", "content": proposals["assistant_content"]},
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": p["id"],
                    "content": json.dumps({"success": True, "message": "Tag assigned"}),
                }
                for p in proposals["pending"]
            ],
        },
    ]
    third = await _turn(confirmed)
    assert [e["text"] for e in third if e["type"] == "text"] == [report]
