# Copyright (c) 2026 Kenneth Stott
# Canary: c32d464c-3f1d-45e9-9725-6e7c468b79a8
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OpenAPI table's loader (REQ-2100, amended 2026-12-02): detected from the spec -- a
collection operation with an array query parameter on the key, sent as its style and explode say,
or a batch operation taking a list of keys in its body --, a batch at most one page, and each
batch's answer matched to its keys by each row's key, whatever order the remote answers in."""

# Requirements: REQ-2100
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from provisa.openapi import by_keys as bk
from provisa.openapi import code_source as oc

pytestmark = pytest.mark.unit


USER = {
    "type": "object",
    "properties": {
        "id": {"type": "integer"},
        "email": {"type": "string"},
        "name": {"type": "string"},
    },
}
USERS = {"type": "array", "items": {"$ref": "#/components/schemas/User"}}


def _ok(schema: dict) -> dict:
    return {"200": {"description": "ok", "content": {"application/json": {"schema": schema}}}}


def _spec(list_params: list[dict] | None = None, **paths: dict) -> dict:
    """An OpenAPI 3 spec: ``GET /users`` (listUsers) taking ``list_params``, and ``paths``."""
    return {
        "openapi": "3.0.3",
        "info": {"title": "t", "version": "1"},
        "paths": {
            "/users": {
                "get": {
                    "operationId": "listUsers",
                    "parameters": list_params or [],
                    "responses": _ok(USERS),
                }
            },
            **paths,
        },
        "components": {"schemas": {"User": USER}},
    }


def _array_param(name: str, items: str = "integer", **declared) -> dict:
    schema = {"type": "array", "items": {"type": items}}
    if "maxItems" in declared:
        schema["maxItems"] = declared.pop("maxItems")
    return {"name": name, "in": "query", "schema": schema, **declared}


def _swagger(parameter: dict) -> dict:
    """A Swagger 2.0 spec whose ``GET /users`` takes ``parameter``."""
    return {
        "swagger": "2.0",
        "info": {"title": "t", "version": "1"},
        "paths": {
            "/users": {
                "get": {
                    "operationId": "listUsers",
                    "parameters": [parameter],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "schema": {"type": "array", "items": {"$ref": "#/definitions/User"}},
                        }
                    },
                }
            }
        },
        "definitions": {"User": USER},
    }


def _swagger_array(name: str, **declared) -> dict:
    return {
        "name": name,
        "in": "query",
        "type": "array",
        "items": {"type": "integer"},
        **declared,
    }


def _loader(spec: dict) -> bk.KeyFetch | None:
    return oc.plan_spec(spec).tables["list_users"].lookup


# -- detection: a collection operation's array query parameter on the key -----------------------


@pytest.mark.parametrize(
    "declared, style",
    [
        ({}, bk.REPEATED),  # form, exploded: OpenAPI 3's default for a query parameter
        ({"style": "form", "explode": True}, bk.REPEATED),
        ({"style": "form", "explode": False}, bk.COMMA),
        ({"style": "pipeDelimited", "explode": False}, bk.PIPE),
        ({"style": "spaceDelimited", "explode": False}, bk.SPACE),
        ({"style": "pipeDelimited"}, bk.PIPE),  # explode defaults to false off form
    ],
)
def test_the_collections_own_array_parameter_is_its_loader_sent_as_its_style(declared, style):
    lookup = _loader(_spec([_array_param("ids", **declared)]))
    assert lookup is not None
    assert (lookup.operation.operation_id, lookup.parameter, lookup.key, lookup.style) == (
        "listUsers",
        "ids",
        "id",
        style,
    )
    assert lookup.own and lookup.batch is None


@pytest.mark.parametrize(
    "declared, style",
    [
        ({}, bk.COMMA),  # csv: Swagger 2.0's default
        ({"collectionFormat": "csv"}, bk.COMMA),
        ({"collectionFormat": "multi"}, bk.REPEATED),
        ({"collectionFormat": "pipes"}, bk.PIPE),
        ({"collectionFormat": "ssv"}, bk.SPACE),
        ({"collectionFormat": "tsv"}, bk.TAB),
    ],
)
def test_a_swagger_2_parameter_is_sent_as_its_collection_format(declared, style):
    lookup = _loader(_swagger(_swagger_array("ids", **declared)))
    assert lookup is not None
    assert (lookup.parameter, lookup.key, lookup.style) == ("ids", "id", style)


@pytest.mark.parametrize(
    "parameter, items, key",
    [
        ("ids", "integer", "id"),
        ("userIds", "integer", "id"),
        ("user_ids", "integer", "id"),
        ("emails", "string", "email"),
    ],
)
def test_a_parameter_named_as_a_columns_plural_and_of_its_type_keys_it(parameter, items, key):
    lookup = _loader(_spec([_array_param(parameter, items)]))
    assert lookup is not None
    assert (lookup.parameter, lookup.key) == (parameter, key)


@pytest.mark.parametrize(
    "parameter",
    [
        _array_param("ids", "string"),  # a list of another type than the column's
        _array_param("colors", "string"),  # named for no column
        _array_param("ids", style="deepObject"),  # lists no values
        {"name": "ids", "in": "query", "schema": {"type": "integer"}},  # no list
    ],
)
def test_a_parameter_listing_no_keys_of_a_column_is_no_loader(parameter):
    assert _loader(_spec([parameter])) is None


def test_another_get_of_the_row_type_requiring_the_list_is_the_loader():
    lookup_op = {
        "get": {
            "operationId": "findUsers",
            "parameters": [_array_param("ids", required=True, style="form", explode=False)],
            "responses": _ok(USERS),
        }
    }
    lookup = _loader(_spec(**{"/users/lookup": lookup_op}))
    assert lookup is not None
    assert (lookup.operation.operation_id, lookup.style, lookup.own) == (
        "findUsers",
        bk.COMMA,
        False,
    )


def test_a_batch_is_at_most_one_page_and_at_most_the_parameters_max_items():
    paged = [
        _array_param("ids", maxItems=500),
        {"name": "limit", "in": "query", "schema": {"type": "integer"}},
        {"name": "offset", "in": "query", "schema": {"type": "integer"}},
    ]
    lookup = _loader(_spec(paged))
    assert lookup is not None
    page = lookup.operation.pagination
    assert page is not None and page.type is not None
    assert lookup.batch == page.page_size < 500
    capped = _loader(_spec([*paged[1:], _array_param("ids", maxItems=7)]))
    assert capped is not None and capped.batch == 7


# -- detection: a batch operation taking a list of keys in its body ------------------------------


def _batch(operation_id: str, body: dict, answers: dict = USERS, path: str = "/users/batch"):
    return {
        path: {
            "post": {
                "operationId": operation_id,
                "requestBody": {"content": {"application/json": {"schema": body}}},
                "responses": _ok(answers),
            }
        }
    }


def test_a_batch_post_whose_body_is_the_list_keys_the_rows_id():
    spec = _spec(**_batch("batchGetUsers", {"type": "array", "items": {"type": "integer"}}))
    lookup = _loader(spec)
    assert lookup is not None
    assert (lookup.operation.operation_id, lookup.parameter, lookup.key, lookup.style) == (
        "batchGetUsers",
        None,
        "id",
        bk.BODY,
    )


def test_a_batch_post_whose_body_holds_the_list_under_one_property_keys_its_column():
    body = {
        "type": "object",
        "required": ["emails"],
        "properties": {"emails": {"type": "array", "items": {"type": "string"}, "maxItems": 50}},
    }
    lookup = _loader(_spec(**_batch("usersBulk", body, path="/users/bulk-get")))
    assert lookup is not None
    assert (lookup.parameter, lookup.key, lookup.style, lookup.batch) == (
        "emails",
        "email",
        bk.BODY,
        50,
    )


@pytest.mark.parametrize(
    "operation_id, answers, path",
    [
        ("getUsers", USERS, "/users/many"),  # neither its id nor its path says batch or bulk
        ("batchGetUsers", {"$ref": "#/components/schemas/User"}, "/users/batch"),  # no list
        ("batchGetUsers", {"type": "array", "items": {"type": "object"}}, "/users/batch"),
    ],
)
def test_a_post_that_is_no_batch_of_the_row_type_is_no_loader(operation_id, answers, path):
    body = {"type": "array", "items": {"type": "integer"}}
    assert _loader(_spec(**_batch(operation_id, body, answers, path))) is None


# -- the request a batch sends -------------------------------------------------------------------


def _fetch(style: str, parameter: str | None = "ids") -> bk.KeyFetch:
    return bk.KeyFetch(SimpleNamespace(), "id", parameter, style, None)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    "style, sent",
    [
        (bk.REPEATED, [3, 1, 2]),
        (bk.COMMA, "3,1,2"),
        (bk.PIPE, "3|1|2"),
        (bk.SPACE, "3 1 2"),
        (bk.TAB, "3\t1\t2"),
    ],
)
def test_a_query_parameters_keys_are_sent_as_its_style(style, sent):
    assert bk.key_request(_fetch(style), [3, 1, 2]) == ({"ids": sent}, None)


def test_a_bodys_keys_are_the_body_or_its_property():
    assert bk.key_request(_fetch(bk.BODY, None), [3, 1]) == ({}, [3, 1])
    assert bk.key_request(_fetch(bk.BODY, "ids"), [3, 1]) == ({}, {"ids": [3, 1]})


def test_answers_are_matched_to_keys_by_each_rows_key_in_reverse_order():
    rows = [{"id": 3, "n": "c"}, {"id": 2, "n": "b"}, {"id": 1, "n": "a"}, {"n": "no key"}]
    assert bk.by_key(rows, "id") == {
        3: [{"id": 3, "n": "c"}],
        2: [{"id": 2, "n": "b"}],
        1: [{"id": 1, "n": "a"}],
    }


# -- a loader's batch through the code: the call sent, its answer by key -------------------------


ROWS = [{"id": i, "email": f"u{i}@x", "name": f"user{i}"} for i in range(1, 6)]


class _Api(BaseHTTPRequestHandler):
    calls: list[tuple[str, str, str, object]] = []

    def log_message(self, format, *args):  # noqa: A002 -- quiet; the base's own signature
        return

    def _answer(self, ids: list[int]) -> None:
        # Answered in the reverse of the order asked, and an unknown key answered by nothing.
        found = [r for r in ROWS if r["id"] in ids]
        data = json.dumps(sorted(found, key=lambda r: -r["id"])).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 -- the handler's own name
        url = urlsplit(self.path)
        self.calls.append(("GET", url.path, url.query, None))
        listed = parse_qs(url.query).get("ids", [])
        ids = [int(i) for v in listed for i in v.replace("|", ",").split(",")]
        self._answer(ids)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(("POST", urlsplit(self.path).path, "", body))
        self._answer(body if isinstance(body, list) else body["ids"])


@pytest.fixture
def api():
    _Api.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_address[1]}", calls=_Api.calls)
    server.shutdown()
    server.server_close()


@pytest.fixture
def ps(monkeypatch):
    """Provisa's services module, on the path as the host puts it (provisa/python/host.py)."""
    import importlib

    from provisa.python.source import HOST

    monkeypatch.syspath_prepend(str(HOST.parent / "services"))
    module = importlib.import_module("provisa_services")
    yield module
    sys.modules.pop("provisa_services", None)


async def _load(spec: dict, api) -> dict:
    code = oc.OpenAPICode(source_id="users-src", spec=spec, base_url=api.url)
    keys = {f"h{i}": {"id": i} for i in (1, 3, 9)}
    return await code._load("list_users", code.plan.tables["list_users"], keys)


def _names(loaded: dict) -> dict:
    return {h: [r["name"] for r in rows] for h, rows in loaded.items()}


_ANSWERED = {"h1": ["user1"], "h3": ["user3"], "h9": []}


@pytest.mark.parametrize(
    "declared, query",
    [
        ({"style": "form", "explode": False}, "ids=1%2C3%2C9"),
        ({}, "ids=1&ids=3&ids=9"),
        ({"style": "pipeDelimited", "explode": False}, "ids=1%7C3%7C9"),
    ],
)
async def test_a_batch_is_one_get_its_rows_given_to_their_keys(ps, api, declared, query):
    loaded = await _load(_spec([_array_param("ids", **declared)]), api)
    assert _names(loaded) == _ANSWERED
    assert api.calls == [("GET", "/users", query, None)]


@pytest.mark.parametrize(
    "body, sent",
    [
        ({"type": "array", "items": {"type": "integer"}}, [1, 3, 9]),
        (
            {
                "type": "object",
                "properties": {"ids": {"type": "array", "items": {"type": "integer"}}},
            },
            {"ids": [1, 3, 9]},
        ),
    ],
)
async def test_a_batch_is_one_post_its_rows_given_to_their_keys(ps, api, body, sent):
    loaded = await _load(_spec(**_batch("batchGetUsers", body)), api)
    assert _names(loaded) == _ANSWERED
    assert api.calls == [("POST", "/users/batch", "", sent)]
