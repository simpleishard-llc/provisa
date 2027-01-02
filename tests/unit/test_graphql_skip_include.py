# Copyright (c) 2026 Kenneth Stott
# Canary: 5a0d7c1e-3f42-4b96-8e17-c9d26b80f4a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``@skip`` and ``@include`` (GraphQL specification, 3.13.1 and 3.13.2), asked of a running
server. Where something is left selected, the answer is the one to the same query with what is
left out deleted by hand; a selection left empty answers ``{}``."""

# Requirements: REQ-007, REQ-011

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import httpx
import pytest

from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _TRIPS_TABLE,
    _ask,
    _connect,
    _kept,
    _launched,
    _send,
    _state,
    postgres,  # noqa: F401 -- the fixture `server` reads
)

pytestmark = pytest.mark.unit


def _relationship(name: str, cardinality: str, target: str = "trips") -> dict[str, Any]:
    return {
        "id": f"trips-{name}",
        "source_table_id": "trips",
        "target_table_id": target,
        "source_column": "id",
        "target_column": "id",
        "cardinality": cardinality,
        "graphql_alias": name,
    }


_NOTES_TABLES = """
;CREATE TABLE public.notes (id integer PRIMARY KEY, zone text);
INSERT INTO public.notes VALUES (1, 'a'), (2, 'a'), (3, 'b');
CREATE TABLE public.marks (id integer PRIMARY KEY, zone text);
CREATE TABLE public.locked (id integer PRIMARY KEY, zone text)
"""


def _table(
    source: str, name: str, readers: Sequence[str] = ("analyst", "reader"), **more: Any
) -> dict[str, Any]:
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": n,
                "data_type": t,
                "visible_to": [*readers],
                "is_primary_key": n == "id",
            }
            for n, t in (("id", "integer"), ("zone", "varchar"))
        ],
        **more,
    }


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    # `analyst` is granted the insert and does not hold the `write` right it takes.
    writes = [
        {"role": role, "operation": "insert", "columns": ["id", "zone"]}
        for role in ("reader", "analyst")
    ]
    with _launched(
        postgres,
        "provisa_skip_include",
        setup=_TRIPS_TABLE + _NOTES_TABLES,
        tables=(
            _table("sales-pg", "notes", enable_group_by=True, write_grants=writes),
            _table("fares-pg", "marks", write_grants=writes),
            _table("fares-pg", "locked", readers=["reader"]),
        ),
        relationships=[
            _relationship("alike", "one-to-many"),
            _relationship("same", "many-to-one"),
            _relationship("hidden", "many-to-one", "locked"),
        ],
    ) as boot:
        yield boot


def _answer(
    boot: WorkerBoot,
    query: str,
    variables: dict[str, Any] | None = None,
    role: str = "analyst",
) -> Any:
    got = _ask(boot, query, variables, role=role, **_PYTHONS)
    body = json.loads(got.body)
    assert got.status == 200 and "errors" not in body, body
    return body["data"]


_T = "trips(order_by: {id: asc})"

#: A query with conditions, its variables, and the query it is once they are applied.
_AS_IF_DELETED: dict[str, tuple[str, dict[str, Any] | None, str]] = {
    "skip true": (f"{{ {_T} {{ id zone @skip(if: true) }} }}", None, f"{{ {_T} {{ id }} }}"),
    "skip false": (f"{{ {_T} {{ id zone @skip(if: false) }} }}", None, f"{{ {_T} {{ id zone }} }}"),
    "include true": (
        f"{{ {_T} {{ id zone @include(if: true) }} }}",
        None,
        f"{{ {_T} {{ id zone }} }}",
    ),
    "include false": (
        f"{{ {_T} {{ id zone @include(if: false) }} }}",
        None,
        f"{{ {_T} {{ id }} }}",
    ),
    "both, one leaving out": (
        f"{{ {_T} {{ id zone @skip(if: true) @include(if: true) }} }}",
        None,
        f"{{ {_T} {{ id }} }}",
    ),
    "a variable": (
        f"query($w: Boolean!) {{ {_T} {{ id zone @include(if: $w) }} }}",
        {"w": False},
        f"{{ {_T} {{ id }} }}",
    ),
    "a variable's default": (
        f"query($w: Boolean! = false) {{ {_T} {{ id zone @include(if: $w) }} }}",
        None,
        f"{{ {_T} {{ id }} }}",
    ),
    "a root field": (
        f"{{ {_T} {{ id }} trips_by_pk(id: 1) @skip(if: true) {{ id }} }}",
        None,
        f"{{ {_T} {{ id }} }}",
    ),
    "a list": (
        f"{{ {_T} {{ id alike @skip(if: true) {{ id }} }} }}",
        None,
        f"{{ {_T} {{ id }} }}",
    ),
    "an object's field": (
        f"{{ {_T} {{ id same {{ id zone @skip(if: true) }} }} }}",
        None,
        f"{{ {_T} {{ id same {{ id }} }} }}",
    ),
    "a list's field": (
        f"{{ {_T} {{ id alike {{ id zone @skip(if: true) }} }} }}",
        None,
        f"{{ {_T} {{ id alike {{ id }} }} }}",
    ),
    "one row by its key": (
        "{ trips_by_pk(id: 1) { id zone @skip(if: true) } }",
        None,
        "{ trips_by_pk(id: 1) { id } }",
    ),
    "an aggregate's function": (
        "{ trips_aggregate { aggregate { count max @skip(if: true) { id } } } }",
        None,
        "{ trips_aggregate { aggregate { count } } }",
    ),
    "an aggregate's column": (
        "{ trips_aggregate { aggregate { count max { id zone @skip(if: true) } } } }",
        None,
        "{ trips_aggregate { aggregate { count max { id } } } }",
    ),
    "a group's function": (
        "{ s__notesGroupBy(by: [zone]) { aggregate { count max @skip(if: true) { id } } } }",
        None,
        "{ s__notesGroupBy(by: [zone]) { aggregate { count } } }",
    ),
    "an aggregate's nodes": (
        "{ trips_aggregate { aggregate { count } nodes @skip(if: true) { id } } }",
        None,
        "{ trips_aggregate { aggregate { count } } }",
    ),
}


@pytest.mark.parametrize("name", _AS_IF_DELETED)
def test_what_is_left_out_is_as_if_it_were_not_written(server, name):
    query, variables, deleted = _AS_IF_DELETED[name]
    assert _answer(server, query, variables) == _answer(server, deleted)


#: Three trips, and an object for each.
_EMPTIED: dict[str, tuple[str, Any]] = {
    "the document": ("{ trips @skip(if: true) { id } }", {}),
    "a root's rows": (f"{{ {_T} {{ id @skip(if: true) }} }}", {"trips": [{}, {}, {}]}),
    "a limited root's rows": (
        "{ trips(order_by: {id: asc}, limit: 2) { id @skip(if: true) } }",
        {"trips": [{}, {}]},
    ),
    "no row": ("{ trips(where: {id: {_eq: 99}}) { id @skip(if: true) } }", {"trips": []}),
    "the row of a key": ("{ trips_by_pk(id: 1) { id @skip(if: true) } }", {"trips_by_pk": {}}),
    "no row of a key": ("{ trips_by_pk(id: 99) { id @skip(if: true) } }", {"trips_by_pk": None}),
    "an object": (
        f"{{ {_T} {{ id same {{ id @skip(if: true) }} }} }}",
        {"trips": [{"id": i, "same": {}} for i in (1, 2, 3)]},
    ),
    "a list": (
        f"{{ {_T} {{ id alike {{ id @skip(if: true) }} }} }}",
        {"trips": [{"id": i, "alike": [{}]} for i in (1, 2, 3)]},
    ),
    "a list in a list": (
        f"{{ {_T} {{ id alike {{ id alike {{ id @skip(if: true) }} }} }} }}",
        {"trips": [{"id": i, "alike": [{"id": i, "alike": [{}]}]} for i in (1, 2, 3)]},
    ),
    "an object in an emptied-but-for-it list": (
        f"{{ {_T} {{ alike {{ id @skip(if: true) same {{ id @skip(if: true) }} }} }} }}",
        {"trips": [{"alike": [{"same": {}}]}] * 3},
    ),
    "an aggregate's function": (
        "{ trips_aggregate { aggregate { count max { id @skip(if: true) } } } }",
        {"trips_aggregate": {"aggregate": {"count": 3, "max": {}}}},
    ),
    "an aggregate": (
        "{ trips_aggregate { aggregate { count @skip(if: true) } } }",
        {"trips_aggregate": {"aggregate": {}}},
    ),
    "an aggregate's field": (
        "{ trips_aggregate { aggregate @skip(if: true) { count } } }",
        {"trips_aggregate": {}},
    ),
    "a group's functions": (
        "{ s__notesGroupBy(by: [zone]) { groupKey aggregate { count @skip(if: true) } } }",
        {
            "s__notesGroupBy": [
                {"groupKey": {"zone": "a"}, "aggregate": {}},
                {"groupKey": {"zone": "b"}, "aggregate": {}},
            ]
        },
    ),
    "a group's rows": (
        "{ s__notesGroupBy(by: [zone]) { groupKey nodes { id @skip(if: true) } } }",
        {
            "s__notesGroupBy": [
                {"groupKey": {"zone": "a"}, "nodes": [{}, {}]},
                {"groupKey": {"zone": "b"}, "nodes": [{}]},
            ]
        },
    ),
    "groups": (
        "{ s__notesGroupBy(by: [zone]) { groupKey @skip(if: true) } }",
        {"s__notesGroupBy": [{}, {}]},
    ),
    "the schema's own": (
        "{ __schema { queryType { name @skip(if: true) } } }",
        {"__schema": {"queryType": {}}},
    ),
    "an aggregate's rows": (
        "{ trips_aggregate { aggregate { count } nodes { id @skip(if: true) } } }",
        {"trips_aggregate": {"aggregate": {"count": 3}, "nodes": [{}, {}, {}]}},
    ),
}


@pytest.mark.parametrize("name", _EMPTIED)
def test_a_selection_left_empty_answers_an_object_with_no_field(server, name):
    query, answer = _EMPTIED[name]
    assert _answer(server, query) == answer


def test_each_value_of_the_variable_has_its_own_plan_and_its_own_kept_read(server):
    query = (
        "query($w: Boolean!, $n: Int!) "
        "{ trips(where: {id: {_gt: $n}}, order_by: {id: asc}) { id zone @include(if: $w) } }"
    )

    def asked(w: bool, n: int, **how: str) -> set[str]:
        (rows,) = json.loads(_ask(server, query, {"w": w, "n": n}, **how).body)["data"].values()
        assert [r["id"] for r in rows] == [i for i in (1, 2, 3) if i > n]
        return set(rows[0])

    for how in (_PYTHONS, {}):
        for n, w in enumerate((True, False, True, False, True)):
            assert asked(w, n % 3, **how) == ({"id", "zone"} if w else {"id"})
    _kept(server, query, {"w": True, "n": 0})
    _kept(server, query, {"w": False, "n": 0})
    served = _state(server)["served"]
    assert asked(True, 1) == {"id", "zone"}
    assert asked(False, 1) == {"id"}
    assert _state(server)["served"] == served + 2


@pytest.mark.parametrize(
    ("query", "variables"),
    [
        ("query($w: Boolean!) { trips { id zone @skip(if: $w) } }", None),
        ("query($w: Boolean!) { trips { id zone @skip(if: $w) } }", {"w": None}),
        ("query($w: Boolean!) { trips { id zone @skip(if: $w) } }", {"w": "false"}),
        ("{ trips { id zone @skip } }", None),
    ],
    ids=["no value", "null", "text", "no if"],
)
def test_a_condition_with_no_boolean_is_refused(server, query, variables):
    got = _ask(server, query, variables, **_PYTHONS)
    answer = json.loads(got.body)
    assert answer["errors"] and "data" not in answer, got


def test_a_mutation_left_out_writes_nothing_and_needs_no_right(server):
    """``reader`` may insert marks; ``analyst``, with no ``write`` right, may not."""
    one = "insert_marks_one(object: {id: %d}) @skip(if: $w) { id }"
    query = (
        f"mutation($w: Boolean!) {{ a: insert_marks_one(object: {{id: 1}}) {{ id }} b: {one % 2} }}"
    )
    assert _answer(server, query, {"w": True}, "reader") == {"a": {"id": 1}}
    alone = f"mutation($w: Boolean!) {{ {one % 3} }}"
    assert _ask(server, alone, {"w": False}, **_PYTHONS).status == 403
    assert _answer(server, alone, {"w": True}) == {}
    assert _answer(server, "{ marks { id } }") == {"marks": [{"id": 1}]}


@pytest.mark.parametrize(
    ("selection", "answer"),
    [
        (
            "insert_marks(objects: [{id: 11}]) { affected_rows returning { id @skip(if: true) } }",
            {"insert_marks": {"affected_rows": 1, "returning": [{}]}},
        ),
        (
            "insert_marks(objects: [{id: 12}]) { affected_rows @skip(if: true) }",
            {"insert_marks": {}},
        ),
        (
            "insert_marks_one(object: {id: 13}) { id @skip(if: true) }",
            {"insert_marks_one": {}},
        ),
        ("PROVISAS(input: {id: 14}) { affected_rows @skip(if: true) }", None),
    ],
    ids=["returning", "a response", "one row", "a count"],
)
def test_a_mutation_whose_answer_is_left_empty_still_writes(server, selection, answer):
    if answer is None:
        schema = _answer(server, "{ __schema { mutationType { fields { name } } } }", role="reader")
        names = [f["name"] for f in schema["__schema"]["mutationType"]["fields"]]
        (name,) = [n for n in names if "otes" in n]
        selection = selection.replace("PROVISAS", name)
        answer = {name: {}}
        table, n = "s__notes(where: {id: {eq: 14}})", 14
    else:
        n = int(selection.partition("id: ")[2][:2])
        table = f"marks(where: {{id: {{_eq: {n}}}}})"
    assert _answer(server, f"mutation {{ {selection} }}", role="reader") == answer
    assert [*_answer(server, f"{{ {table} {{ id }} }}").values()] == [[{"id": n}]]


@pytest.mark.parametrize(
    ("query", "variables", "frame"),
    [
        (
            "subscription($w: Boolean!) { trips(order_by: {id: asc}) { id zone @skip(if: $w) } }",
            {"w": True},
            {"data": {"trips": [{"id": 1}, {"id": 2}, {"id": 3}]}},
        ),
        (
            "subscription($w: Boolean!) "
            "{ trips(order_by: {id: asc}, limit: 1) { id same { id @skip(if: $w) } } }",
            {"w": True},
            {"data": {"trips": [{"id": 1, "same": {}}]}},
        ),
        (
            "subscription($w: Boolean!, $n: Int) { trips_stream(batch_size: 3, "
            "cursor: {initial_value: {id: 1}}) "
            "{ id zone @skip(if: $w) alike(where: {id: {_eq: $n}}) { id @skip(if: $w) } } }",
            {"w": True, "n": 2},
            {"data": {"trips_stream": [{"id": 2, "alike": [{}]}, {"id": 3, "alike": []}]}},
        ),
        (
            "subscription { trips @skip(if: true) { id } }",
            {},
            {"errors": [{"message": "No subscription fields"}]},
        ),
    ],
    ids=["a field", "an object", "a stream", "the document"],
)
def test_a_subscription_reads_what_is_left(server, query, variables, frame):
    with httpx.stream(
        "POST",
        f"http://127.0.0.1:{server.ports['http']}/data/graphql",
        json={"query": query, "variables": variables},
        headers={"X-Provisa-Role": "analyst", "Accept": "text/event-stream"},
        timeout=30,
    ) as got:
        first = next(line for line in got.iter_lines() if line)
    assert json.loads(first.removeprefix("data: ")) == frame


def test_a_subscriptions_root_field_takes_no_condition_on_a_variable(server):
    query = "subscription($w: Boolean!) { trips @skip(if: $w) { id } }"
    answer = json.loads(_ask(server, query, {"w": False}, **_PYTHONS).body)
    (error,) = answer["errors"]
    assert "root field takes no @skip or @include" in error["message"]


_COMPILE = (
    "mutation($input: CompileQueryInput!) "
    "{ compileQuery(input: $input) { rootField sql semanticSql compiledCypher cypherError apis } }"
)


def _panel_refuses(boot: WorkerBoot, query: str) -> str:
    asked = {"role": "analyst", "query": query}
    body = json.dumps({"query": _COMPILE, "variables": {"input": asked}}).encode()
    with _connect(boot) as sock:
        got = _send(sock, "POST", "/admin/graphql", body, {"X-Provisa-Role": "org_admin"})
    (error,) = json.loads(got.body)["errors"]
    return error["message"]


def test_what_is_left_may_be_a_relationship_the_reader_may_not_follow(server):
    """It is refused as the same query with what is left out deleted by hand is (REQ-2426)."""
    deleted = "{ trips { hidden { id } } }"
    conditional = "{ trips { id @skip(if: true) hidden { id } } }"
    assert _answer(server, "{ trips_by_pk(id: 1) { id hidden { id } } }") == {
        "trips_by_pk": {"id": 1}
    }
    (said,) = json.loads(_ask(server, deleted, **_PYTHONS).body)["errors"]
    assert "not available to you" in said["message"]
    got = _ask(server, conditional, **_PYTHONS)
    assert json.loads(got.body)["errors"] == [{"message": said["message"]}]
    assert "not available to you" in _panel_refuses(server, conditional)
    emptied = "{ trips(limit: 1) { id @skip(if: true) hidden @skip(if: true) { id } } }"
    assert _answer(server, emptied) == {"trips": [{}]}


def _panel(boot: WorkerBoot, query: str, variables: dict[str, Any]) -> list[dict[str, Any]]:
    asked = {"role": "org_admin", "query": query, "variables": variables}
    body = json.dumps({"query": _COMPILE, "variables": {"input": asked}}).encode()
    with _connect(boot) as sock:
        got = _send(sock, "POST", "/admin/graphql", body, {"X-Provisa-Role": "org_admin"})
    answer = json.loads(got.body)
    assert got.status == 200 and not answer.get("errors"), got
    return answer["data"]["compileQuery"]


def test_the_plan_panel_and_the_links_show_what_is_left(server):
    conditional = (
        "query($w: Boolean!) { trips_by_pk(id: 1) @include(if: $w) { id } "
        f"{_T} {{ id zone @include(if: $w) same {{ id zone @include(if: $w) }} }} }}"
    )
    left = f"{{ {_T} {{ id same {{ id }} }} }}"
    shown = _panel(server, conditional, {"w": False})
    assert shown == _panel(server, left, {})
    assert shown[0]["compiledCypher"] and all(a["query"] for a in shown[0]["apis"].values())


def test_the_plan_panel_of_a_selection_left_empty(server):
    assert _panel(server, "{ trips @skip(if: true) { id } }", {}) == []
    (shown,) = _panel(server, "{ trips { id same { id @skip(if: true) } } }", {})
    assert shown["compiledCypher"] is None
    assert "@skip" in shown["cypherError"]
    (shown,) = _panel(server, "{ trips { id @skip(if: true) } }", {})
    assert shown["semanticSql"].startswith("SELECT 1 FROM")
