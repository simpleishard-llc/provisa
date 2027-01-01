# Copyright (c) 2026 Kenneth Stott
# Canary: 9c2e4a71-6b0d-4f83-b5e2-0d7a1c93f6e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in remote GraphQL source read by Provisa's Rust worker answers as the graphql_remote
source's own read does (REQ-2267, amended 2026-12-25: the same answers, value for value, the same
paging, retries, limits and error texts).

Each case scripts one remote's answers and reads it twice: through the worker, and through
:func:`provisa.graphql_remote.executor.execute_remote`, the read the code source made in Python
before it ran in Rust. Both must send the same requests and answer the same rows, warning or
error."""

# Requirements: REQ-2267, REQ-309, REQ-1350
from __future__ import annotations

import asyncio
import json
import time

import pytest
from graphql import build_schema, get_introspection_query, graphql_sync

from provisa.codesource import worker as w
from provisa.core.statement_warnings import collecting
from provisa.graphql_remote import discovered as gd
from provisa.graphql_remote.executor import execute_remote
from tests.graphql_worker import Served, in_turn, remote_graphql

pytestmark = pytest.mark.unit

SDL = """
type Address { city: String street: String }
type Item { id: ID! name: String address: Address }
type Owner { name: String things(first: Int, after: String): ItemConnection! }
type PageInfo { hasNextPage: Boolean! endCursor: String }
type ItemConnection { nodes: [Item] pageInfo: PageInfo! }
type ItemEdge { cursor: String! node: Item }
type ItemEdges { edges: [ItemEdge] pageInfo: PageInfo! }
type Query {
  items(limit: Int): [Item!]!
  pages(first: Int, after: String): ItemConnection!
  edged(first: Int, after: String): ItemEdges!
}
"""


def _introspected() -> dict:
    result = graphql_sync(build_schema(SDL), get_introspection_query())
    assert result.errors is None and result.data is not None
    return result.data["__schema"]


def _config(url: str, **limits) -> dict:
    return {
        "url": url,
        "auth": None,
        "namespace": "",
        "schema": _introspected(),
        "max_object_depth": 5,
        "max_list_depth": 2,
        "max_list_items": 2,
        "max_rows": 10_000,
        "loader_batch": 2,
        "field_overrides": None,
        **limits,
    }


ITEMS = [
    {"id": "i1", "name": "one", "address": {"city": "Oslo", "street": None}},
    {"id": "i2", "name": "two", "address": None},
    {"id": "i3", "name": "three", "address": {"city": "Rome", "street": "Via"}},
]


def _page(rows: list[dict], more: bool, cursor: str | None, *, edges: bool = False) -> dict:
    listed = {"edges": [{"cursor": "c", "node": r} for r in rows]} if edges else {"nodes": rows}
    return {**listed, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}


def _ok(field: str, value) -> tuple[int, dict, dict]:
    return 200, {"data": {field: value}}, {}


def _said(raised: BaseException) -> str:
    return f"{type(raised).__name__}: {raised}"


def _both(tmp_path, answers: list, name: str, **limits):
    """``name`` read through the worker and through execute_remote, each from a remote answering
    ``answers`` in turn: each read's requests, and its rows and warnings or its error's text."""
    with remote_graphql() as remote:
        plan = gd.plan(_config(remote.url, **limits))
        table = plan.tables[name]
        read = table.read

        def through_worker():
            served = Served(tmp_path, plan)
            try:
                with collecting() as raised:
                    rows = served.table(name)
                return rows, list(raised)
            finally:
                served.stop()

        def through_python():
            async def run():
                with collecting() as raised:
                    answer = await execute_remote(
                        url=plan.config["url"],
                        auth=None,
                        field_name=read.field_name,
                        columns=[c.selection for c in table.columns],
                        variables=None,
                        required_args=read.required_args() or None,
                        limit=plan.config["max_list_items"],
                        pagination=read.pagination,
                        rows_path=read.rows_path,
                        max_rows=plan.config["max_rows"],
                    )
                return [r for r in answer.rows if isinstance(r, dict)], list(raised)

            return asyncio.run(run())

        out = []
        for read_it in (through_worker, through_python):
            remote.answer = in_turn(*answers)
            remote.requests.clear()
            try:
                answered = read_it()
            except w.CodeFailed as failed:
                answered = failed.said
            except Exception as raised:  # noqa: BLE001 -- the Python read's error, compared by text
                answered = _said(raised)
            out.append((list(remote.requests), answered))
    return out


def _same(worker, python) -> None:
    (sent, answered), (expected_sent, expected) = worker, python
    assert sent == expected_sent
    if isinstance(expected, str):
        assert answered == expected
        return
    rows, warnings = answered
    expected_rows, expected_warnings = expected
    assert warnings == expected_warnings
    # The worker's rows are the table's columns as Arrow gives them back (a nested object
    # column is json, read back as the value it is); the Python read's are the remote's objects.
    columns = [c for c in rows[0]] if rows else []
    assert rows == [{c: r.get(c) for c in columns} for r in expected_rows]


def test_a_list_reads_its_rows_with_its_limit(tmp_path):
    worker, python = _both(tmp_path, [_ok("items", ITEMS)], "items")
    _same(worker, python)
    assert "items(limit: 2)" in worker[0][0]["query"]


def test_a_field_that_needs_a_selection_of_subfields_is_dropped_and_asked_again(tmp_path):
    refused = (
        200,
        {"errors": [{"message": "Field 'address' of type 'Address' must have a selection of subfields"}]},
        {},
    )  # fmt: skip
    rows = [{k: v for k, v in r.items() if k != "address"} for r in ITEMS]
    worker, python = _both(tmp_path, [refused, _ok("items", rows)], "items")
    _same(worker, python)
    assert len(worker[0]) == 2 and "address" not in worker[0][1]["query"]


def test_errors_beside_the_data_fail_the_read_with_the_remotes_errors(tmp_path):
    answer = (
        200,
        {"data": {"items": ITEMS}, "errors": [{"message": "no", "path": ["items", 0, "name"]}]},
        {},
    )
    worker, python = _both(tmp_path, [answer], "items")
    _same(worker, python)
    assert worker[1].startswith("RemoteErrors: Remote GraphQL errors: [{'message': 'no'")


def test_a_lone_backslash_u_is_read_as_the_characters_it_is(tmp_path):
    body = b'{"data": {"items": [{"id": "C:\\users", "name": "x"}]}}'
    worker, python = _both(tmp_path, [(200, body, {})], "items")
    _same(worker, python)
    assert worker[1][0][0]["id"] == "C:\\users"


def test_an_answer_that_is_not_json_fails_with_the_parsers_words(tmp_path):
    worker, python = _both(tmp_path, [(200, b"<html>busy</html>", {})], "items")
    _same(worker, python)
    assert worker[1].startswith("JSONDecodeError: ")


def test_a_refusal_with_a_short_retry_after_is_asked_again(tmp_path):
    wait = (429, {"message": "slow down"}, {"Retry-After": "0"})
    worker, python = _both(tmp_path, [wait, _ok("items", ITEMS)], "items")
    _same(worker, python)
    assert len(worker[0]) == 2


def test_a_refusal_asking_for_too_long_a_wait_fails_as_the_status_it_is(tmp_path):
    wait = (403, {"message": "later"}, {"Retry-After": "999"})
    worker, python = _both(tmp_path, [wait], "items")
    _same(worker, python)
    assert worker[1].startswith("HTTPStatusError: Client error '403 Forbidden'")


def test_a_server_error_fails_as_the_status_it_is(tmp_path):
    worker, python = _both(tmp_path, [(500, {"message": "boom"}, {})], "items")
    _same(worker, python)
    assert len(worker[0]) == 1


def test_a_connection_is_read_page_by_page(tmp_path):
    answers = [
        _ok("pages", _page(ITEMS[:2], True, "2")),
        _ok("pages", _page(ITEMS[2:], False, None)),
    ]
    worker, python = _both(tmp_path, answers, "pages")
    _same(worker, python)
    assert [r["variables"] for r in worker[0]] == [{"pageCursor": None}, {"pageCursor": "2"}]


def test_an_edges_connection_is_read_page_by_page(tmp_path):
    answers = [
        _ok("edged", _page(ITEMS[:2], True, "2", edges=True)),
        _ok("edged", _page(ITEMS[2:], False, None, edges=True)),
    ]
    worker, python = _both(tmp_path, answers, "edged")
    _same(worker, python)


def test_a_missing_connection_has_no_rows(tmp_path):
    worker, python = _both(tmp_path, [_ok("pages", None)], "pages")
    _same(worker, python)
    assert worker[1] == ([], [])


def test_a_page_the_gateway_gives_up_on_is_asked_again_at_half_the_size(tmp_path):
    answers = [(502, {"message": "timeout"}, {}), _ok("pages", _page(ITEMS[:1], False, None))]
    worker, python = _both(tmp_path, answers, "pages")
    _same(worker, python)
    assert ["first: 2" in r["query"] for r in worker[0]] == [True, False]
    assert "first: 1" in worker[0][1]["query"]


def test_a_page_the_gateway_gives_up_on_at_one_row_fails_by_name(tmp_path):
    worker, python = _both(tmp_path, [(504, {}, {})], "pages", max_list_items=1)
    _same(worker, python)
    assert "will not compute even one row" in worker[1]


def test_a_connection_read_cut_at_max_rows_answers_its_rows_and_the_warning(tmp_path):
    answers = [
        _ok("pages", _page(ITEMS[:2], True, "2")),
        _ok("pages", _page(ITEMS[2:], True, "3")),
    ]
    worker, python = _both(tmp_path, answers, "pages", max_rows=3)
    _same(worker, python)
    rows, warnings = worker[1]
    assert [r["id"] for r in rows] == ["i1", "i2", "i3"]
    assert [x.code for x in warnings] == ["api.answer_row_cut"]


def test_a_cancelled_read_drops_its_request(tmp_path):
    """A read Provisa stops is dropped in the worker: the remote sees its caller hang up and the
    worker serves the next read."""
    import threading

    release = threading.Event()

    def held(_body: dict):
        release.wait(5)
        return _ok("items", ITEMS)

    with remote_graphql(held) as remote:
        served = Served(tmp_path, gd.plan(_config(remote.url)))
        try:
            reader = threading.Thread(target=lambda: _read_ignoring(served))
            reader.start()
            deadline = time.monotonic() + 5
            while not remote.requests and time.monotonic() < deadline:
                time.sleep(0.01)
            assert remote.requests, "the read reached the remote"
            served.worker.stop()
            reader.join(5)
            assert not reader.is_alive()
        finally:
            release.set()
            served.stop()


def _read_ignoring(served: Served) -> None:
    try:
        served.table("items")
    except w.WorkerFailed:
        pass  # the worker was stopped mid-read: what this test does


def test_the_rows_are_the_values_the_remote_answered_never_coerced(tmp_path):
    """A value of another type than its column's goes to Arrow as the remote answered it, as
    Python's host gave it to pyarrow: a number in a text column fails the read as pyarrow does."""
    answer = _ok("items", [{"id": 7, "name": "seven", "address": None}])
    with remote_graphql(in_turn(answer)) as remote:
        served = Served(tmp_path, gd.plan(_config(remote.url)))
        try:
            with pytest.raises(w.CodeFailed) as failed:
                served.table("items")
        finally:
            served.stop()
    assert failed.value.said == "ArrowTypeError: Expected bytes, got a 'int' object"


def test_the_json_column_is_the_object_the_remote_answered(tmp_path):
    with remote_graphql(in_turn(_ok("items", ITEMS))) as remote:
        served = Served(tmp_path, gd.plan(_config(remote.url)))
        try:
            rows = served.table("items")
        finally:
            served.stop()
    assert [r["address"] for r in rows] == [r["address"] for r in ITEMS]
    assert json.dumps(rows[0]["address"]) == json.dumps(ITEMS[0]["address"])


# -- each value as the Python host gave it to Arrow -------------------------------------------------
# The expected values and error texts are what the source's code answered when Python's host
# served it (origin/main 6aa1e07620), the same remote answers read through it.

VALUES_SDL = """
scalar Custom
enum Color { RED GREEN }
type Obj { x: Float y: String }
type Thing { f: Float i: Int b: Boolean s: String e: Color l: [Float] o: Obj c: Custom }
type Query { things: [Thing!]! }
"""
_ARROW = "source 'gql-src', export 'things': "
VALUES = [
    ("f", "10", 10.0),
    ("f", "1e22", 1e22),
    ("f", "-0.0", -0.0),
    ("f", '"10"', _ARROW + "ArrowInvalid: Could not convert '10' with type str: tried to convert to double"),
    ("f", "123456789012345678", _ARROW + "ArrowInvalid: Integer value 123456789012345678 is outside of the range exactly representable by a IEEE 754 double precision value"),
    ("i", "5.0", 5),
    ("i", "5.5", 5),
    ("i", "true", _ARROW + "ArrowTypeError: Expected integer, got bool"),
    ("i", '"5"', _ARROW + "ArrowInvalid: Could not convert '5' with type str: tried to convert to int64"),
    ("i", "18446744073709551616", _ARROW + "OverflowError: Python int too large to convert to C long"),
    ("i", "-9223372036854775808", -9223372036854775808),
    ("b", "1", _ARROW + "ArrowInvalid: Could not convert 1 with type int: tried to convert to boolean"),
    ("s", '"caf\\u00e9 \\ud83d\\ude00"', "caf\u00e9 \U0001f600"),
    ("s", "7", _ARROW + "ArrowTypeError: Expected bytes, got a 'int' object"),
    ("s", '{"a": 1}', _ARROW + "ArrowTypeError: Expected bytes, got a 'dict' object"),
    ("e", '"RED"', '"RED"'),
    ("e", "3", "3"),
    ("l", "[1.5, 2, null]", "[1.5,2,null]"),
    ("l", '["\\u00e9"]', '["\\u00e9"]'),
    ("o", '{"x": 1.0, "y": "\\u00e9"}', '{"x":1.0,"y":"\\u00e9"}'),
    ("o", '{"x": 1e400}', '{"x":Infinity}'),
    ("c", '"2026-01-02"', "2026-01-02"),
    ("c", "12.25", _ARROW + "ArrowTypeError: Expected bytes, got a 'float' object"),
]  # fmt: skip


@pytest.fixture(scope="module")
def things(tmp_path_factory):
    """One worker serving ``things``, and the answer its remote gives next."""
    from graphql import build_schema as build

    introspected = graphql_sync(build(VALUES_SDL), get_introspection_query()).data
    answer: list[bytes] = [b""]
    with remote_graphql(lambda _body: (200, answer[0], {})) as remote:
        config = {**_config(remote.url), "schema": introspected["__schema"]}
        served = Served(tmp_path_factory.mktemp("things"), gd.plan(config))
        try:
            yield served, answer
        finally:
            served.stop()


@pytest.mark.parametrize(
    ("column", "raw", "expected"), VALUES, ids=[f"{c}={r}" for c, r, _ in VALUES]
)
def test_each_value_is_what_the_python_host_gave_arrow(things, column, raw, expected):
    import pyarrow as pa

    from provisa.codesource.arrow_rows import row_schema, schema_text
    from provisa.codesource.table import landed_context

    served, answer = things
    answer[0] = ('{"data": {"things": [{"%s": %s}]}}' % (column, raw)).encode()
    export = served.manifest.export("things")
    try:
        rows = [
            row
            for ipc in served.worker.batches(
                "things",
                "table",
                [],
                [],
                schema=schema_text(row_schema(served.manifest, export)),
                takes=export.takes,
                context=landed_context(served.manifest, export),
            )
            for row in pa.ipc.open_stream(ipc).read_all().to_pylist()
        ]
    except w.CodeFailed as failed:
        assert str(failed).split("\nTraceback")[0] == expected
        return
    assert [list(r) for r in rows] == [["f", "i", "b", "s", "e", "l", "o", "c"]]
    assert rows[0][column] == expected
    if isinstance(expected, float):
        assert str(rows[0][column]) == str(expected)  # -0.0 keeps its sign
