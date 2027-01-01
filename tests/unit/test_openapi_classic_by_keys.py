# Copyright (c) 2026 Kenneth Stott
# Canary: 39304593-ce09-45fc-a75a-c05bc08c71bc
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A classic OpenAPI table joined on its parameter fetches a join's keys a batch at a time
(REQ-2100, amended 2026-12-02): the key fetch is detected from the spec when the table is
registered and kept with the table's spec on its source's row; a statement reading the table once
per key of a join makes one call per batch -- at most the parameter's maxItems or one page --,
each answer matched to its key by the row's key, and each key's answer kept as its own fill for
the table's TTL."""

# Requirements: REQ-2100
from __future__ import annotations

import math

import httpx
import pytest
import respx
from sqlalchemy import insert, select

from provisa.api.data.materialization import statement_scratch
from tests.sql_text import materialize_api_to_engine_cache as _materialize_api_to_engine_cache
from provisa.api_source import engine_cache, fill_cache
from provisa.api_source.models import ApiColumn, ApiColumnType, ApiEndpoint, ParamType
from provisa.api_source.openapi_endpoint import (
    BY_KEYS,
    TABLE_SPECS_KEY,
    openapi_operation,
    endpoint_columns,
    table_key_fetches,
)
from provisa.federation.replica_address import ReplicaRoutes
from provisa.openapi import by_keys as bk
from tests.unit.test_api_fill_cache import (  # noqa: F401 -- store, _clean: its fixtures
    BASE,
    _api_source,
    _clean,
    _registered,
    store,
)
from tests.bound_statements import held_remote

pytestmark = pytest.mark.unit

USER = {
    "type": "object",
    "properties": {
        "id": {"type": "integer"},
        "owner_id": {"type": "integer"},
        "name": {"type": "string"},
    },
}


def _ok(schema: dict) -> dict:
    return {"200": {"description": "ok", "content": {"application/json": {"schema": schema}}}}


def _spec(**paths: dict) -> dict:
    """``GET /users/{userId}`` (getUser, one User), and ``paths``."""
    return {
        "openapi": "3.0.3",
        "info": {"title": "t", "version": "1"},
        "paths": {
            "/users/{userId}": {
                "get": {
                    "operationId": "getUser",
                    "parameters": [
                        {
                            "name": "userId",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer"},
                        }
                    ],
                    "responses": _ok({"$ref": "#/components/schemas/User"}),
                }
            },
            **paths,
        },
        "components": {"schemas": {"User": USER}},
    }


def _list(operation_id: str, *parameters: dict) -> dict:
    users = {"type": "array", "items": {"$ref": "#/components/schemas/User"}}
    return {
        "get": {
            "operationId": operation_id,
            "parameters": list(parameters),
            "responses": _ok(users),
        }
    }


def _ids(name: str = "ids", *, required: bool = True, max_items: int | None = 2) -> dict:
    schema: dict = {"type": "array", "items": {"type": "integer"}}
    if max_items is not None:
        schema["maxItems"] = max_items
    return {"name": name, "in": "query", "required": required, "schema": schema}


def _fetches(spec: dict, table: str) -> dict[str, dict]:
    match = openapi_operation(spec, "api", table, None)
    return table_key_fetches(spec, match, endpoint_columns(match))


# -- detection at registration ----------------------------------------------------------------


def test_a_table_read_by_its_path_parameter_is_fetched_through_a_lookup_of_its_row_type():
    fetch = _fetches(_spec(**{"/users/lookup": _list("lookupUsers", _ids())}), "getUser")["id"]
    assert fetch["input"] == "userId"  # User.id is the key getUser's userId is one of
    assert (fetch["path"], fetch["method"], fetch["own"]) == ("/users/lookup", "GET", False)
    assert (fetch["parameter"], fetch["style"], fetch["batch"]) == ("ids", bk.REPEATED, 2)


def test_a_collection_taking_the_list_as_an_option_is_a_key_fetch_too():
    spec = _spec(**{"/users": _list("listUsers", _ids(required=False, max_items=None))})
    fetch = _fetches(spec, "getUser")["id"]
    assert (fetch["path"], fetch["input"], fetch["batch"]) == ("/users", "userId", None)


def test_a_tables_own_scalar_parameter_on_a_column_is_batched_by_its_own_list_parameter():
    scalar = {"name": "owner_id", "in": "query", "schema": {"type": "integer"}}
    spec = _spec(**{"/users": _list("listUsers", scalar, _ids("ownerIds", required=False))})
    fetch = _fetches(spec, "listUsers")["owner_id"]
    # ownerIds is owner_id's plural, case folded, as the GraphQL detector matches it.
    assert (fetch["own"], fetch["input"], fetch["parameter"]) == (True, "owner_id", "ownerIds")


def test_a_spec_with_no_list_of_keys_keeps_no_fetch():
    assert _fetches(_spec(), "getUser") == {}


async def test_registration_keeps_the_fetches_with_the_tables_spec_on_its_source(control_plane):
    from provisa.api_source.openapi_endpoint import (
        register_openapi_endpoint,
        register_openapi_source,
    )
    from provisa.core.models import Column, Table
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import domains, sources

    spec = _spec(**{"/users/lookup": _list("lookupUsers", _ids())})
    table = Table(
        source_id="api",
        domain_id="d",
        schema_name="openapi",
        table_name="getUser",
        columns=[Column(name="id", data_type="integer", visible_to=["admin"])],
    )
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="d"))
        await conn.execute_core(
            insert(sources).values(id="api", type="openapi", mapping={"exclude": ["x"]})
        )
        await register_openapi_source(conn, "api", BASE)
        await table_repo.upsert(conn, table)
        returned = await register_openapi_endpoint(conn, table, spec=spec, ttl=60)
        mapping = (
            await conn.execute_core(select(sources.c.mapping).where(sources.c.id == "api"))
        ).scalar_one()
    assert mapping["exclude"] == ["x"]  # the rest of the source's mapping is kept
    assert mapping[TABLE_SPECS_KEY]["getUser"][BY_KEYS] == returned == _fetches(spec, "getUser")


# -- a join's keys, a batch a call -------------------------------------------------------------

USERS = {i: {"id": i, "owner_id": 100 + i, "name": f"user {i}"} for i in range(1, 6)}


def _users_endpoint() -> ApiEndpoint:
    return ApiEndpoint(
        source_id="api",
        path="/users/{userId}",
        table_name="getUser",
        columns=[
            ApiColumn(name="id", type=ApiColumnType.integer),
            ApiColumn(name="owner_id", type=ApiColumnType.integer),
            ApiColumn(name="name", type=ApiColumnType.string),
            ApiColumn(
                name="userId",
                type=ApiColumnType.integer,
                param_type=ParamType.path,
                param_name="userId",
                param_only=True,
            ),
        ],
    )


def _registration(endpoint: ApiEndpoint, cache_ttl: int | None) -> dict:
    registered = _registered(endpoint, cache_ttl=cache_ttl)
    for column in registered["columns"]:
        if column.get("native_filter_type"):
            column["column_name"] = f"_nf_{column['column_name']}"
    return registered


@pytest.fixture
def remote():
    """The users API: a lookup answering the ids it is sent in REVERSE order, and the one-user
    read a join's key is otherwise one call of."""
    lookups: list[list[int]] = []
    singles: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/users/lookup":
            ids = [int(i) for i in request.url.params.get_list("ids")]
            lookups.append(ids)
            return httpx.Response(200, json=[USERS[i] for i in reversed(ids) if i in USERS])
        singles.append(request.url.path)
        return httpx.Response(200, json=USERS[int(request.url.path.rsplit("/", 1)[1])])

    with respx.mock:
        respx.route(host="api.test").mock(side_effect=answer)
        yield lookups, singles


@pytest.fixture
def joined(request, monkeypatch):
    """A statement reading getUser once per key of a join (nf_extractor.bind_parameters names
    each read ``getUser__nf<k>``): ``read(keys)`` plans it and gives each read's rows."""
    state, con = request.getfixturevalue("store")
    endpoint = _users_endpoint()
    spec = _spec(**{"/users/lookup": _list("lookupUsers", _ids())})
    state.api_sources = {"api": _api_source()}
    state.api_endpoints = {("api", "getUser"): endpoint}
    state.openapi_specs = held_remote(
        {"api": {"spec": spec, TABLE_SPECS_KEY: {"getUser": {BY_KEYS: _fetches(spec, "getUser")}}}}
    )
    state.source_cache = {"api": {"cache_ttl": 600}}
    state.response_cache_default_ttl = 300
    state.tenant_db = None
    state.hot_manager = None
    state.replica_routes = ReplicaRoutes()
    state.graphql_remote_sources = held_remote({})
    state.source_types = {"api": "openapi"}
    monkeypatch.setattr(engine_cache, "_scope", lambda: "scope")
    monkeypatch.setattr("provisa.executor.redirect._org_overrides_resolver", None)
    monkeypatch.setattr(engine_cache, "schedule_drop", lambda *a, **k: None)

    def set_ttl(cache_ttl: int | None) -> dict:
        registration = _registration(endpoint, cache_ttl)
        state.tables = [registration]
        return registration

    async def read(keys: list[int], cache_ttl: int | None = 60) -> dict[int, list]:
        registration = set_ttl(cache_ttl)
        reads = {f"getUser__nf{k}": ("getUser", {"userId": key}) for k, key in enumerate(keys)}
        sql = " UNION ALL ".join(f"SELECT id, name FROM {name}" for name in reads)
        with statement_scratch():
            rewrites, inline, dropped = await _materialize_api_to_engine_cache(
                sql, state, table_ids=[registration["id"]], read_args=reads
            )
        assert dropped == {}
        answers: dict[int, list] = {}
        for name, (_, given) in reads.items():
            if name in inline:
                rows = [(r["id"], r["name"]) for r in inline[name].rows]
            else:
                loc, table = rewrites[name]
                held = con.execute(f'SELECT id, name FROM "{loc.catalog}"."{loc.schema}"."{table}"')
                rows = held.fetchall()
            answers[given["userId"]] = sorted(rows)
        return answers

    return state, read


@pytest.mark.parametrize("n", [2, 3, 5])
async def test_a_join_over_n_keys_makes_one_call_per_batch(joined, remote, n):
    lookups, singles = remote
    _, read = joined
    await read(list(range(1, n + 1)))
    assert len(lookups) == math.ceil(n / 2)  # the lookup's maxItems is 2
    assert all(len(batch) <= 2 for batch in lookups)
    assert sorted(k for batch in lookups for k in batch) == list(range(1, n + 1))
    assert singles == []  # no key is read one call of its own


async def test_each_answer_goes_to_its_key_though_the_remote_answers_in_reverse(joined, remote):
    _, read = joined
    answers = await read([1, 2, 3, 4, 9])
    assert answers == {
        **{i: [(i, f"user {i}")] for i in (1, 2, 3, 4)},
        9: [],  # a key the remote answers no row for has none, and is not called alone
    }
    assert remote[1] == []


async def test_each_keys_fill_is_reused_within_the_ttl_and_fetched_again_after(
    joined, remote, monkeypatch
):
    lookups, singles = remote
    _, read = joined
    await read([1, 2, 3], cache_ttl=60)
    assert len(lookups) == 2
    # Another statement within the TTL: its keys already held are not fetched; a new one is.
    answers = await read([2, 3, 4], cache_ttl=60)
    assert lookups[2:] == [[4]]
    assert answers[2] == [(2, "user 2")] and answers[4] == [(4, "user 4")]
    # Past the TTL each key is fetched again, a batch at a time.
    fill_cache._mem_fresh.clear()
    real_time = fill_cache.time.time
    monkeypatch.setattr(fill_cache.time, "time", lambda: real_time() + 3600)
    await read([1, 2], cache_ttl=60)
    assert lookups[3:] == [[1, 2]]
    assert singles == []


@pytest.mark.parametrize("nth", ["first", "second"])
async def test_a_table_one_test_landed_is_not_remembered_in_the_next(joined, remote, nth):
    """Each test's store is its own. The second read finds the first's tables landed, and the
    process remembers them; the next test, reading the same keys, was pointed at them in a store
    that has none (xdist's worksteal runs a file's tests in any order)."""
    _, read = joined
    first = await read([1, 2])
    assert await read([1, 2]) == first == {i: [(i, f"user {i}")] for i in (1, 2)}


async def test_with_a_ttl_of_zero_each_statement_fetches_its_keys_in_batches(joined, remote):
    lookups, singles = remote
    _, read = joined
    first = await read([1, 2, 3], cache_ttl=0)
    second = await read([1, 2, 3], cache_ttl=0)
    assert first == second == {i: [(i, f"user {i}")] for i in (1, 2, 3)}
    assert len(lookups) == 4  # two batches a statement, nothing kept between them
    assert singles == []


@pytest.fixture
def held(request):
    """The store's state (test_api_fill_cache's ``store``)."""
    return request.getfixturevalue("store")[0]


async def test_a_batch_post_sends_its_keys_in_the_body_and_matches_rows_by_key(held):
    """The fill by keys through a batch POST whose body holds the list under one property."""
    state = held
    batch = {
        "post": {
            "operationId": "batchGetUsers",
            "requestBody": {
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["ids"],
                            "properties": {"ids": _ids()["schema"]},
                        }
                    }
                }
            },
            "responses": _ok({"type": "array", "items": {"$ref": "#/components/schemas/User"}}),
        }
    }
    fetch = _fetches(_spec(**{"/users/batch": batch}), "getUser")["id"]
    assert (fetch["method"], fetch["style"], fetch["input"]) == ("POST", bk.BODY, "userId")
    state.api_sources = {"api": _api_source()}
    endpoint = _users_endpoint()
    bodies: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        import json

        ids = json.loads(request.content)["ids"]
        bodies.append(ids)
        return httpx.Response(200, json=[USERS[i] for i in reversed(ids)])

    with respx.mock:
        respx.post(f"{BASE}/users/batch").mock(side_effect=answer)
        with statement_scratch():
            await fill_cache.fill_by_keys(
                state, endpoint, state.api_sources["api"], fetch, [1, 2, 3], 60
            )
    assert bodies == [[1, 2], [3]]
    table = fill_cache.fill_table(state, endpoint, state.api_sources["api"])
    with state.federation_engine.isolated_sync() as conn:
        for key in (1, 2, 3):
            rows = fill_cache.read_rows(conn, table, {"userId": key})
            assert [(r["id"], r["name"]) for r in rows] == [(key, f"user {key}")]


# -- row_materialize: a table's rows by a list of its key (REQ-1865) ---------------------------


async def test_the_keyed_loader_fetches_a_batch_a_call_and_matches_rows_by_key(remote):
    """row_materialize's ``load_keys`` for an OpenAPI table: the keys a batch a call through the
    table's key fetch (the lookup's maxItems is 2), each answer matched to its key by its rows'
    key, though the remote answers in reverse; only the registered columns are kept."""
    from types import SimpleNamespace

    from provisa.events.source_loader import make_openapi_keyed_loader

    lookups, singles = remote
    spec = _spec(**{"/users/lookup": _list("lookupUsers", _ids())})
    state = SimpleNamespace(
        api_sources={"api": _api_source()},
        api_endpoints={("api", "getUser"): _users_endpoint()},
        openapi_specs=held_remote(
            {
                "api": {
                    "spec": spec,
                    TABLE_SPECS_KEY: {"getUser": {BY_KEYS: _fetches(spec, "getUser")}},
                }
            }
        ),
    )
    source = SimpleNamespace(id="api")
    table = SimpleNamespace(
        table_name="getUser",
        columns=[SimpleNamespace(name="id"), SimpleNamespace(name="name")],
    )
    load = make_openapi_keyed_loader(state)
    rows = await load(source, table, ["id"], [(1,), (2,), (3,), (9,), (1,)])
    assert lookups == [[1, 2], [3, 9]]
    assert singles == []
    assert sorted(rows, key=lambda r: r["id"]) == [
        {"id": i, "name": f"user {i}"} for i in (1, 2, 3)
    ]


async def test_the_keyed_loader_refuses_a_table_without_a_key_fetch_by_name():
    from types import SimpleNamespace

    from provisa.events.source_loader import UnsupportedSourceFetch, make_openapi_keyed_loader

    state = SimpleNamespace(
        api_sources={"api": _api_source()},
        api_endpoints={("api", "getUser"): _users_endpoint()},
        openapi_specs=held_remote(
            {"api": {"spec": _spec(), TABLE_SPECS_KEY: {"getUser": {BY_KEYS: {}}}}}
        ),
    )
    table = SimpleNamespace(table_name="getUser", columns=[SimpleNamespace(name="id")])
    with pytest.raises(UnsupportedSourceFetch, match="no operation returning its rows"):
        await make_openapi_keyed_loader(state)(SimpleNamespace(id="api"), table, ["id"], [(1,)])


# -- a source registered again keeps its tables' key fetches -----------------------------------


async def test_registering_the_source_again_recomputes_its_tables_key_fetches(
    control_plane, monkeypatch
):
    """Re-registering an OpenAPI source replaces its spec: each table already registered of it
    is read by the key fetches the NEW spec offers, kept on the source's row and held by this
    process at once, not read lazily later."""
    import json

    from provisa.api import app
    from provisa.api.admin import openapi_router, schema_common
    from provisa.api_source.openapi_endpoint import (
        held_key_fetches,
        register_openapi_endpoint,
        register_openapi_source,
    )
    from provisa.core.models import Column, Table
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import domains, sources

    first = _spec(**{"/users/lookup": _list("lookupUsers", _ids())})
    second = _spec(**{"/users/lookup": _list("lookupUsers", _ids(max_items=3))})
    assert _fetches(first, "getUser") != _fetches(second, "getUser")
    table = Table(
        source_id="api",
        domain_id="d",
        schema_name="openapi",
        table_name="getUser",
        columns=[Column(name="id", data_type="integer", visible_to=["admin"])],
    )
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="d"))
        await conn.execute_core(
            insert(sources).values(id="api", type="openapi", mapping={"exclude": ["x"]})
        )
        await register_openapi_source(conn, "api", BASE)
        await table_repo.upsert(conn, table)
        await register_openapi_endpoint(conn, table, spec=first, ttl=60)

    async def _no_rebuild():
        return True

    monkeypatch.setattr(app.state, "model_db", db, raising=False)
    monkeypatch.setattr(app.state, "openapi_specs", held_remote({}), raising=False)
    monkeypatch.setattr(app, "_rebuild_schemas", _no_rebuild)
    monkeypatch.setattr(schema_common, "_register_source_on_engine", lambda *a, **k: None)
    await openapi_router._load_and_register(
        "api", "", "", None, 300, base_url=BASE, spec_content=json.dumps(second)
    )
    async with db.acquire() as conn:
        mapping = (
            await conn.execute_core(select(sources.c.mapping).where(sources.c.id == "api"))
        ).scalar_one()
    assert mapping["exclude"] == ["x"]  # the rest of the source's mapping is kept
    assert mapping[TABLE_SPECS_KEY] == {"getUser": {BY_KEYS: _fetches(second, "getUser")}}
    assert held_key_fetches(app.state, "api", "getUser") == _fetches(second, "getUser")


async def test_registering_the_source_again_refuses_a_spec_without_a_registered_tables_operation(
    control_plane, monkeypatch
):
    import json

    from provisa.api import app
    from provisa.api.admin import openapi_router
    from provisa.api.errors import ApiError
    from provisa.api_source.openapi_endpoint import (
        register_openapi_endpoint,
        register_openapi_source,
    )
    from provisa.core.models import Column, Table
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import domains, sources

    first = _spec(**{"/users/lookup": _list("lookupUsers", _ids())})
    table = Table(
        source_id="api",
        domain_id="d",
        schema_name="openapi",
        table_name="lookupUsers",
        columns=[Column(name="id", data_type="integer", visible_to=["admin"])],
    )
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="d"))
        await conn.execute_core(insert(sources).values(id="api", type="openapi", mapping={}))
        await register_openapi_source(conn, "api", BASE)
        await table_repo.upsert(conn, table)
        await register_openapi_endpoint(conn, table, spec=first, ttl=60)
    monkeypatch.setattr(app.state, "model_db", db, raising=False)
    monkeypatch.setattr(app.state, "openapi_specs", held_remote({}), raising=False)
    with pytest.raises(ApiError) as refused:
        await openapi_router._load_and_register(
            "api", "", "", None, 300, base_url=BASE, spec_content=json.dumps(_spec())
        )
    assert refused.value.code == "openapi.registered_table_no_operation"
    assert "lookupUsers" in str(refused.value.detail)
    async with db.acquire() as conn:
        mapping = (
            await conn.execute_core(select(sources.c.mapping).where(sources.c.id == "api"))
        ).scalar_one()
    assert "lookupUsers" in mapping[TABLE_SPECS_KEY]  # nothing was written
