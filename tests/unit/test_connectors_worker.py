# Copyright (c) 2026 Kenneth Stott
# Canary: f734442c-5fe4-4cb0-809d-2ef503d75479
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The built-in connectors' Rust worker (REQ-2267): what it is given of a source, how one that
cannot start is told, and what a cancelled read leaves behind. What it answers is in the tests of
the type it serves (test_openapi_code_source.py and its neighbours)."""

# Requirements: REQ-2267
from __future__ import annotations

import copy
import dataclasses
import json
import time

import pytest

from provisa.codesource import builtin
from provisa.codesource import worker as w
from provisa.codesource.arrow_rows import row_schema, schema_text
from provisa.codesource.connectors import PROGRAM
from provisa.openapi.code_source import OpenAPICode, write_code
from tests.openapi_worker import (
    HOLD,
    Linked,
    Refusal,
    Remote,
    Served,
    remote,  # noqa: F401 -- fixture
    remote_api,
    serve,  # noqa: F401 -- fixture
)

pytestmark = pytest.mark.unit

_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Shop", "version": "1"},
    "servers": [{"url": "https://api.shop.test"}],
    "paths": {
        "/orders": {
            "get": {
                "operationId": "listOrders",
                "parameters": [{"name": "region", "in": "query", "schema": {"type": "string"}}],
                "responses": {
                    "200": {
                        "description": "ok",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {"id": {"type": "integer"}},
                                    },
                                }
                            }
                        },
                    }
                },
            }
        }
    },
}


def _code(directory, base_url: str = "https://api.shop.test", auth: dict | None = None):
    write_code(directory, source_id="shop", spec=_SPEC, base_url=base_url, auth=auth)
    return directory


def test_an_openapi_source_is_served_by_the_compiled_program(tmp_path):
    _, command = builtin.served(_code(tmp_path / "code"), "openapi")
    assert command.argv_for("fd:3") == [str(PROGRAM), "fd:3"]
    assert PROGRAM.is_file(), f"{PROGRAM} is not built (rust/build-local.sh)"


def test_the_code_directory_holds_data_alone(tmp_path):
    assert sorted(p.name for p in _code(tmp_path / "code").iterdir()) == [
        "source.json",
        "spec.json",
    ]


def test_the_operations_name_the_credentials_secret_and_hold_no_value_or_reference(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SHOP_TOKEN", "tok-from-env")
    auth = {"type": "bearer", "token": "${env:SHOP_TOKEN}"}
    directory = _code(tmp_path / "code", auth=auth)
    _, command = builtin.served(directory, "openapi")
    assert command.stdin is not None
    assert '{"$secret": "credential"}' in command.stdin
    given = [command.stdin, *command.argv_for("fd:3"), *command.env.values()]
    assert not [text for text in given if "tok-from-env" in text or "SHOP_TOKEN" in text]


def test_a_worker_that_cannot_read_its_operations_is_refused_with_what_it_said(tmp_path):
    _, command = builtin.served(_code(tmp_path / "code"), "openapi")
    broken = w.Worker("shop", "0" * 64, dataclasses.replace(command, stdin='{"type": "gopher"}'))
    with pytest.raises(w.WorkerFailed, match="its host ended before it was ready") as refused:
        broken.start()
    assert 'provisa-connectors: source type "gopher" is not one served' in str(refused.value)


def test_a_worker_that_reads_none_of_its_operations_is_refused_by_name(tmp_path):
    """The host ends with a document larger than a pipe holds still unread."""
    _, command = builtin.served(_code(tmp_path / "code"), "openapi")
    large = dataclasses.replace(
        command, argv=lambda _address: ["/bin/sh", "-c", "exit 3"], stdin="x" * 4_000_000
    )
    with pytest.raises(w.WorkerFailed, match="its host ended before it was ready"):
        w.Worker("shop", "0" * 64, large).start()


def _read_each(served: Served, *regions: str):
    export = served.manifest.export("list_orders")
    schema = row_schema(served.manifest, export)
    calls = [([region], ["region"]) for region in regions]
    return served.worker.batches_each(
        "list_orders", calls, schema=schema_text(schema), takes=export.takes
    )


def test_a_cancelled_read_drops_its_request_in_flight(tmp_path, remote: Remote, serve):  # noqa: F811
    served = serve(_code(tmp_path / "code", remote.url))
    remote.answer("GET", "/orders", [{"id": 1}], HOLD, [{"id": 3}])
    batches = _read_each(served, "north", "south")
    next(batches)
    assert remote.held.wait(10), "the second call is in flight"

    batches.close()

    assert remote.dropped.wait(10), "its connection was let go"
    assert served.table("list_orders") == [{"id": 3}]


def test_a_cancelled_read_makes_no_later_retry(tmp_path, remote: Remote, serve):  # noqa: F811
    served = serve(_code(tmp_path / "code", remote.url))
    remote.answer("GET", "/orders", [{"id": 1}], Refusal(503, "1"), [{"id": 2}])
    batches = _read_each(served, "north", "south")
    next(batches)
    deadline = time.monotonic() + 10
    while len(remote.calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)

    batches.close()

    time.sleep(1.5)  # past the second its API asked it to wait
    assert [call.query["region"] for call in remote.calls] == [["north"], ["south"]]


def test_the_operations_are_the_items_the_manifest_declares(tmp_path):
    code = OpenAPICode.load(_code(tmp_path / "code"))
    operations = json.loads(json.dumps(code.operations()))
    names = {e.name for e in code.manifest().exports if e.kind != "discover"}
    assert names == {*operations["tables"], *operations["queries"], *operations["commands"]}


@pytest.mark.parametrize("auth", ["api_key", "bearer"])
def test_a_next_page_carries_the_credential_at_the_sources_own_address(
    tmp_path,
    remote: Remote,  # noqa: F811
    serve,  # noqa: F811
    auth,
):
    """The next page the Link header names is read; at another address, without the credential."""
    given = {
        "api_key": {
            "type": "api_key",
            "api_key": "${secret:K}",
            "header_name": "X-Api-Key",
            "location": "header",
        },
        "bearer": {"type": "bearer", "token": "${secret:K}"},
    }[auth]
    spec = copy.deepcopy(_SPEC)
    spec["paths"]["/orders"]["get"]["responses"]["200"]["headers"] = {
        "Link": {"schema": {"type": "string"}}
    }
    write_code(tmp_path / "code", source_id="shop", spec=spec, base_url=remote.url, auth=given)
    served = serve(tmp_path / "code", credential="value-1")
    with remote_api() as other:
        remote.answer("GET", "/orders", Linked([{"id": 1}], f"{remote.url}/orders/2"))
        remote.answer("GET", "/orders/2", Linked([{"id": 2}], f"{other.url}/orders/3"))
        other.answer("GET", "/orders/3", Linked([{"id": 3}], f"{remote.url}/orders/4"))
        remote.answer("GET", "/orders/4", [{"id": 4}])
        assert [r["id"] for r in served.table("list_orders")] == [1, 2, 3, 4]
    assert ["value-1" in str(c.headers) for c in remote.calls] == [True, True, True]
    assert ["value-1" in str(c.headers) for c in other.calls] == [False]
    assert other.calls[0].headers["user-agent"] == remote.calls[0].headers["user-agent"]


@pytest.mark.parametrize("auth", [{"type": "bearer", "token": "${secret:K}"}, None])
def test_a_next_page_elsewhere_that_asks_for_the_credential_says_it_was_withheld(
    tmp_path,
    remote: Remote,  # noqa: F811
    serve,  # noqa: F811
    auth,
):
    """A source with no credential has none to withhold, and its refusal says nothing of one."""
    spec = copy.deepcopy(_SPEC)
    spec["paths"]["/orders"]["get"]["responses"]["200"]["headers"] = {
        "Link": {"schema": {"type": "string"}}
    }
    write_code(tmp_path / "code", source_id="shop", spec=spec, base_url=remote.url, auth=auth)
    served = serve(tmp_path / "code", credential="value-1")
    with remote_api() as other:
        remote.answer("GET", "/orders", Linked([{"id": 1}], f"{other.url}/orders/2"))
        other.answer("GET", "/orders/2", Refusal(401, ""))
        with pytest.raises(Exception, match="401") as refused:
            list(served.table("list_orders"))
    said = str(refused.value)
    assert ("was withheld" in said) is (auth is not None), said
    if auth is not None:
        assert f"{other.url} is not" in said and remote.url in said and "Authorization" in said
        assert "set the configured address" in said and "value-1" not in said
