# Copyright (c) 2026 Kenneth Stott
# Canary: 1ddc9d34-7ec1-40b1-a2ae-e7ed7b0a7c94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2234: Register Table reads the columns of every table it lists, one after another.

An OpenAPI table's columns were read by parsing the source's whole spec again at each table. The
Stripe spec has 273 read operations and took seconds to parse, so a table far down its list could
not be picked for minutes. A spec is parsed once per source and loaded spec; a spec loaded again
(the source re-registered) is parsed again.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api.admin import schema_query
from provisa.openapi import mapper
from tests.bound_statements import held_remote


def _spec(*operation_ids: str) -> dict:
    item = {
        "type": "array",
        "items": {"type": "object", "properties": {"id": {"type": "integer"}}},
    }
    return {
        "openapi": "3.0.0",
        "paths": {
            f"/{op}": {
                "get": {
                    "operationId": op,
                    "responses": {
                        "200": {"content": {"application/json": {"schema": item}}},
                    },
                }
            }
            for op in operation_ids
        },
    }


@pytest.fixture
def parses(monkeypatch):
    """Counts the spec parses, and serves a source `api` whose spec is set by the test."""
    import provisa.api.app as app

    calls: list[dict] = []
    real = mapper.parse_spec

    def counted(spec, *args, **kwargs):
        calls.append(spec)
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(mapper, "parse_spec", counted)
    state = SimpleNamespace(source_types={"api": "openapi"}, openapi_specs=held_remote({}))
    monkeypatch.setattr(app, "state", state)
    monkeypatch.setattr(schema_query, "_engine_reaches_live", lambda _s, _t: False)
    return SimpleNamespace(calls=calls, state=state)


def _load(state, spec: dict) -> None:
    state.openapi_specs.hold("api", {"spec": spec, "base_url": "https://api.test"}, version=0)


async def test_each_table_read_parses_the_spec_once(parses):
    spec = _spec("listA", "listB", "listC")
    _load(parses.state, spec)
    for table in ("listA", "listB", "listC"):
        columns = await schema_query._introspect_available_columns("api", "openapi", table)
        assert [c.name for c in columns] == ["id"]
    assert parses.calls == [spec]


async def test_a_spec_loaded_again_is_parsed_again(parses):
    first = _spec("listA")
    _load(parses.state, first)
    await schema_query._introspect_available_columns("api", "openapi", "listA")
    second = _spec("listA", "listNew")
    _load(parses.state, second)
    columns = await schema_query._introspect_available_columns("api", "openapi", "listNew")
    assert [c.name for c in columns] == ["id"]
    assert parses.calls == [first, second]


async def test_a_table_under_another_schema_name_is_listed_from_the_spec(parses):
    """A configuration registers an operation under a schema name of its own, in snake case. The
    check of its columns' types (REQ-2320) asked the engine, which holds no such table, on a
    runtime of its own after every model build (UI e2e run 51580639898). The state here has no
    engine: asking one fails."""
    _load(parses.state, _spec("findPetsByStatus"))
    columns = await schema_query._introspect_available_columns(
        "api", "default", "find_pets_by_status"
    )
    assert [(c.name, c.data_type) for c in columns] == [("id", "integer")]


async def test_a_table_listed_from_the_spec_drifts_only_when_the_spec_changes(parses):
    """The first check records what the spec says of a table no type was recorded of; the next
    finds no drift, so its columns are read. Another type in the spec is drift (REQ-2320)."""
    from provisa.api import column_drift

    table = {
        "source_id": "api",
        "schema_name": "default",
        "table_name": "find_pets_by_status",
        "columns": [{"column_name": "id"}],
    }
    listing = schema_query._introspect_available_columns
    key = ("api", "default", "find_pets_by_status", "id")
    spec = _spec("findPetsByStatus")
    _load(parses.state, spec)
    drifts, recorded = await column_drift.found([table], listing, {}, {}, {"api": "openapi"})
    assert drifts == {} and set(recorded) == {key}
    assert await column_drift.found([table], listing, {}, recorded, {"api": "openapi"}) == ({}, {})
    changed = _spec("findPetsByStatus")
    answer = changed["paths"]["/findPetsByStatus"]["get"]["responses"]["200"]
    items = answer["content"]["application/json"]["schema"]["items"]
    items["properties"]["id"] = {"type": "string"}
    _load(parses.state, changed)
    drifts, _first = await column_drift.found([table], listing, {}, recorded, {"api": "openapi"})
    assert set(drifts) == {key}
