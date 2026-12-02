# Copyright (c) 2026 Kenneth Stott
# Canary: 6d1f8a3e-92b4-4c7a-8e05-3b7c4a1d9f26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A connection read declares its paging variable with the type the remote gives ``after``
(REQ-309): PostGraphile types it ``Cursor``, Relay and GitHub ``String``."""

import json

import httpx
import pytest
import respx

from provisa.graphql_remote.executor import (
    execute_remote,
    table_query,
    whole_connection,
)
from provisa.graphql_remote.mapper import map_schema

URL = "https://remote.example/graphql"


def _scalar(name: str) -> dict:
    return {"kind": "SCALAR", "name": name, "ofType": None}


def _introspection(after_type: dict) -> dict:
    def obj(name: str, fields: list[dict]) -> dict:
        return {"kind": "OBJECT", "name": name, "description": None, "fields": fields}

    def field(name: str, type_ref: dict, args: list[dict] | None = None) -> dict:
        return {"name": name, "description": None, "type": type_ref, "args": args or []}

    def arg(name: str, type_ref: dict) -> dict:
        return {"name": name, "description": None, "defaultValue": None, "type": type_ref}

    def named(name: str) -> dict:
        return {"kind": "OBJECT", "name": name, "ofType": None}

    non_null = lambda t: {"kind": "NON_NULL", "name": None, "ofType": t}  # noqa: E731
    return {
        "queryType": {"name": "Query"},
        "mutationType": None,
        "types": [
            obj(
                "Query",
                [
                    field(
                        "allThings",
                        named("ThingsConnection"),
                        [arg("first", _scalar("Int")), arg("after", after_type)],
                    )
                ],
            ),
            obj(
                "ThingsConnection",
                [
                    field(
                        "nodes",
                        non_null(
                            {"kind": "LIST", "name": None, "ofType": non_null(named("Thing"))}
                        ),
                    ),
                    field("pageInfo", non_null(named("PageInfo"))),
                ],
            ),
            obj("Thing", [field("id", non_null(_scalar("Int")))]),
            obj(
                "PageInfo",
                [
                    field("hasNextPage", non_null(_scalar("Boolean"))),
                    field("endCursor", _scalar("Cursor")),
                ],
            ),
            {"kind": "SCALAR", "name": "Int", "description": None, "fields": None},
            {"kind": "SCALAR", "name": "Boolean", "description": None, "fields": None},
            {"kind": "SCALAR", "name": "String", "description": None, "fields": None},
            {"kind": "SCALAR", "name": "Cursor", "description": None, "fields": None},
        ],
    }


def _table(after_type: dict) -> dict:
    tables, _, _ = map_schema(_introspection(after_type), "pg", "src", "")
    (table,) = tables
    return table


POSTGRAPHILE = _scalar("Cursor")
RELAY = _scalar("String")


def test_a_postgraphile_connection_declares_its_cursor_as_cursor():
    table = _table(POSTGRAPHILE)
    query = table_query(table, ["id"], 50)
    assert "$pageCursor: Cursor)" in query
    assert "after: $pageCursor" in query
    assert "String" not in query


def test_a_relay_connection_declares_its_cursor_as_string():
    query = table_query(_table(RELAY), ["id"], 50)
    assert "$pageCursor: String)" in query


def test_a_non_null_after_keeps_its_mark():
    non_null_cursor = {"kind": "NON_NULL", "name": None, "ofType": POSTGRAPHILE}
    assert "$pageCursor: Cursor!)" in table_query(_table(non_null_cursor), ["id"], 50)


def test_a_table_without_the_introspected_cursor_type_is_refused_by_name():
    table = _table(RELAY)
    table["pagination"] = {k: v for k, v in table["pagination"].items() if k != "cursor_type"}
    with pytest.raises(ValueError, match="cursor_type"):
        table_query(table, ["id"], 50)


def _page(ids: list[int], cursor: str | None) -> httpx.Response:
    connection = {
        "nodes": [{"id": i} for i in ids],
        "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
    }
    return httpx.Response(200, json={"data": {"allThings": connection}})


@respx.mock
async def test_execute_remote_sends_the_cursor_variable_with_the_remotes_type():
    route = respx.post(URL).mock(side_effect=[_page([1], "c1"), _page([2], None)])
    table = _table(POSTGRAPHILE)
    answer = await execute_remote(
        URL,
        None,
        table["field_name"],
        ["id"],
        rows_path=table["rows_path"],
        pagination=table["pagination"],
        limit=1,
    )
    assert [r["id"] for r in answer.rows] == [1, 2]
    sent = [json.loads(c.request.content) for c in route.calls]
    assert all("$pageCursor: Cursor)" in s["query"] for s in sent)
    assert [s["variables"] for s in sent] == [{"pageCursor": None}, {"pageCursor": "c1"}]


@respx.mock
async def test_whole_connection_sends_the_cursor_variable_with_the_remotes_type():
    route = respx.post(URL).mock(side_effect=[_page([1], "c1"), _page([2], None)])
    table = _table(POSTGRAPHILE)
    pages = whole_connection(
        URL,
        None,
        table["field_name"],
        ["id"],
        table["rows_path"],
        table="pg.things",
        page_size=1,
        max_rows=None,
        cursor_type=table["pagination"]["cursor_type"],
    )
    rows = [r async for page in pages for r in page]
    assert [r["id"] for r in rows] == [1, 2]
    assert all(
        "$pageCursor: Cursor)" in json.loads(c.request.content)["query"] for c in route.calls
    )


def _legacy_table(after_type: dict) -> dict:
    """A table spec stored before ``pagination.cursor_type`` existed."""
    table = _table(after_type)
    table["pagination"] = {k: v for k, v in table["pagination"].items() if k != "cursor_type"}
    return table


def test_a_table_spec_without_cursor_type_takes_it_from_the_stored_schema():
    from provisa.api.app_loaders import _give_cursor_types, _lacks_cursor_type

    table = _legacy_table(POSTGRAPHILE)
    assert _lacks_cursor_type(table)
    _give_cursor_types([table], _introspection(POSTGRAPHILE))
    assert table["pagination"]["cursor_type"] == "Cursor"
    assert table["pagination"]["limit_arg"] == "first"
    assert "$pageCursor: Cursor)" in table_query(table, ["id"], 50)


def test_the_stored_schema_without_the_field_is_refused_by_name():
    from provisa.graphql_remote.mapper import cursor_type_in_schema

    with pytest.raises(ValueError, match="allThings"):
        cursor_type_in_schema(_introspection(POSTGRAPHILE), "allThings", ["nope", "nodes"])
