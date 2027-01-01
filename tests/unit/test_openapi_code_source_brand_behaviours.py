# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e8d17-3f6a-4c92-9e41-a27c8d03f6b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The brand behaviours of the in-process OpenAPI source, served through the built-in OpenAPI code
source (REQ-2267: one serving path per type; REQ-1874: brands ride it).

- a client credentials grant carries its brand's ``token_params`` (Auth0's ``audience``);
- a read follows a next-page cursor the answer holds deeper than one level or in camelCase;
- a GET whose row schema has no properties is a generated command that reads, never a table.

Each source's code is written as its save writes it (provisa/codesource/builtin.py) and served by
the Rust worker its reads are served by; the remote is a real HTTP server on loopback."""

# Requirements: REQ-2267, REQ-1874, REQ-1924, REQ-318
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from provisa.codesource.builtin import _openapi_code
from provisa.openapi import code_source as oc
from tests.openapi_worker import remote, serve  # noqa: F401 -- fixtures

pytestmark = pytest.mark.unit

API = "https://api.vendor.test"


def _obj(**properties) -> dict:
    return {"type": "object", "properties": properties}


def _list_spec(answer: dict, params: dict[str, str]) -> dict:
    return {
        "openapi": "3.0.0",
        "info": {"title": "Vendor", "version": "1"},
        "servers": [{"url": API}],
        "paths": {
            "/things": {
                "get": {
                    "operationId": "listThings",
                    "parameters": [
                        {"name": n, "in": "query", "schema": {"type": t}} for n, t in params.items()
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {"application/json": {"schema": answer}},
                        }
                    },
                }
            }
        },
    }


_ROW = _obj(id={"type": "string"}, name={"type": "string"})


def _paged(**extra) -> dict:
    answer = _obj(data={"type": "array", "items": _ROW}, **extra)
    answer["required"] = ["data"]
    return answer


def _saved(tmp_path, spec: dict, mapping: dict | None = None, base_url: str | None = None) -> Path:
    """The source's code as its save writes it from ``spec`` (an inline file path)."""
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    directory = tmp_path / "code"
    _openapi_code(directory, "vendor-src", str(path), mapping or {}, base_url)
    return directory


# -- token_params -----------------------------------------------------------------------------------

_TYPED_SPEC = _list_spec({"type": "array", "items": _ROW}, {})


def _client_credentials(token_url: str) -> dict:
    return {
        "auth": {
            "type": "oauth2_client_credentials",
            "client_id": "provisa-app",
            "client_secret": "${secret:VENDOR_SECRET}",
            "token_url": token_url,
            "token_params": {"audience": "https://vendor.test/api/v2/"},
        }
    }


def test_a_client_credentials_read_sends_the_brands_token_params(tmp_path, remote, serve):  # noqa: F811
    mapping = _client_credentials(f"{remote.url}/oauth/token")
    code = serve(_saved(tmp_path, _TYPED_SPEC, mapping, remote.url), credential="s3cret")
    remote.answer("POST", "/oauth/token", {"access_token": "tok-a", "expires_in": 60})
    remote.answer("GET", "/things", [{"id": "1", "name": "a"}])

    assert code.table("list_things") == [{"id": "1", "name": "a"}]

    (token,) = remote.to("POST", "/oauth/token")
    (things,) = remote.to("GET", "/things")
    assert parse_qs(token.body.decode()) == {
        "grant_type": ["client_credentials"],
        "client_id": ["provisa-app"],
        "client_secret": ["s3cret"],
        "audience": ["https://vendor.test/api/v2/"],
    }
    assert things.headers["authorization"] == "Bearer tok-a"


def test_the_code_directory_keeps_the_token_params_and_never_the_secret(tmp_path):
    mapping = _client_credentials("https://vendor.test/oauth/token")
    code = oc.OpenAPICode.load(_saved(tmp_path, _TYPED_SPEC, mapping))
    assert code.auth is not None
    assert code.auth["token_params"] == {"audience": "https://vendor.test/api/v2/"}
    assert code.auth["client_secret"] == {"$secret": "credential"}


# -- nested cursors ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("brand", "answer", "params", "cursor_param", "pages"),
    [
        (
            "hubspot",
            _paged(paging=_obj(next=_obj(after={"type": "string"}))),
            {"after": "string", "limit": "integer"},
            "after",
            [
                {"data": [{"id": "1", "name": "a"}], "paging": {"next": {"after": "c2"}}},
                {"data": [{"id": "2", "name": "b"}]},
            ],
        ),
        (
            "calcom",
            _paged(pagination=_obj(nextCursor={"type": "string"})),
            {"cursor": "string", "limit": "integer"},
            "cursor",
            [
                {"data": [{"id": "1", "name": "a"}], "pagination": {"nextCursor": "c2"}},
                {"data": [{"id": "2", "name": "b"}], "pagination": {"nextCursor": None}},
            ],
        ),
        (
            "slack",
            _paged(response_metadata=_obj(next_cursor={"type": "string"})),
            {"cursor": "string", "limit": "integer"},
            "cursor",
            [
                {"data": [{"id": "1", "name": "a"}], "response_metadata": {"next_cursor": "c2"}},
                {"data": [{"id": "2", "name": "b"}], "response_metadata": {"next_cursor": ""}},
            ],
        ),
    ],
)
def test_a_read_follows_a_nested_or_camel_case_cursor_to_the_last_page(
    tmp_path,
    remote,  # noqa: F811
    serve,  # noqa: F811
    brand,
    answer,
    params,
    cursor_param,
    pages,
):
    code = serve(_saved(tmp_path, _list_spec(answer, params), base_url=remote.url))
    remote.answer("GET", "/things", *pages)

    rows = code.table("list_things")

    # Each row also carries the read's parameters as columns (endpoint_columns), unbound here.
    assert [{k: r[k] for k in ("id", "name")} for r in rows] == [
        {"id": "1", "name": "a"},
        {"id": "2", "name": "b"},
    ], brand
    sent = [call.query.get(cursor_param) for call in remote.to("GET", "/things")]
    assert sent == [None, ["c2"]], brand


# -- propertyless GETs ------------------------------------------------------------------------------

_PROPERTYLESS_SPEC = {
    "openapi": "3.0.1",
    "info": {"title": "Shelter", "version": "1"},
    "servers": [{"url": API}],
    "paths": {
        "/dogs": {
            "get": {
                "operationId": "listDogs",
                "responses": {
                    "200": {
                        "description": "the dogs",
                        "content": {
                            "application/json": {
                                "schema": {"type": "array", "items": {"type": "object"}}
                            }
                        },
                    }
                },
            }
        }
    },
}


def test_a_propertyless_get_is_generated_as_a_command_and_no_table(tmp_path):
    exports = oc.OpenAPICode.load(_saved(tmp_path, _PROPERTYLESS_SPEC)).manifest().exports
    assert [e.name for e in exports if e.kind == "table"] == []
    assert [e.name for e in exports if e.kind == "command"] == ["listDogs"]


def test_a_propertyless_gets_command_reads_its_json(tmp_path, remote, serve):  # noqa: F811
    code = serve(_saved(tmp_path, _PROPERTYLESS_SPEC, base_url=remote.url))
    remote.answer("GET", "/dogs", [{"name": "rex", "age": 3}])

    assert code.command("listDogs") == [{"name": "rex", "age": 3}]
    assert [c.method for c in remote.calls] == ["GET"]
