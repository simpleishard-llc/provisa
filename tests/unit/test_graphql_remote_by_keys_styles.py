# Copyright (c) 2026 Kenneth Stott
# Canary: dc433230-f977-49a4-a6d1-a70094e79c9f
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2100: a remote GraphQL source detects each key-batch style its schema offers -- a filter
with ``in`` or ``_in`` on the key (Prisma ``where``, PostGraphile ``filter``), a root field taking
one list of the key returning the type (plural fields such as ``usersByIds``), and Apollo
Federation ``_entities`` -- and fetches a list of keys in one request, its answer matched to the
keys by each row's key, never by position.

The schemas are real (graphql-core), introspected with the query Provisa sends, and the remote
answering the fetch executes the same schema; it answers in an order of its own."""

# Requirements: REQ-2100, REQ-1865

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
import respx
from graphql import build_schema, graphql_sync

from provisa.graphql_remote import discovered as gd
from provisa.graphql_remote.by_keys import ENTITY_KEYS, entity_keys, key_fetches
from provisa.graphql_remote.introspect import INTROSPECTION_QUERY, introspect_schema
from provisa.graphql_remote.mapper import map_schema
from tests.bound_statements import held_remote

_URL = "http://remote.test/graphql"

_USERS = {1: ("ada@x.org", "Ada"), 2: ("grace@x.org", "Grace"), 3: ("edsger@x.org", "Edsger")}

_PRISMA = build_schema(
    """
    input IntFilter { equals: Int, in: [Int!], notIn: [Int!] }
    input StringFilter { equals: String, contains: String }
    input UserWhereInput { AND: [UserWhereInput!], id: IntFilter, name: StringFilter }
    type User { id: Int! name: String }
    type Query { users(where: UserWhereInput, take: Int): [User!]! }
    """
)

_POSTGRAPHILE = build_schema(
    """
    input UserCondition { id: Int, name: String }
    input IntFilter { equalTo: Int, in: [Int!], notIn: [Int!] }
    input UserFilter { id: IntFilter, and: [UserFilter!] }
    type User { id: Int! name: String }
    type PageInfo { hasNextPage: Boolean!, endCursor: String }
    type UsersConnection { nodes: [User]!, pageInfo: PageInfo!, totalCount: Int! }
    type Query {
      allUsers(first: Int, after: String, condition: UserCondition, filter: UserFilter): UsersConnection
    }
    """
)

_PLURAL = build_schema(
    """
    type User { id: Int! email: String name: String }
    type Query {
      users(limit: Int): [User!]!
      usersByIds(ids: [Int!]!): [User]!
      usersByEmails(emails: [String!]!, includeDeleted: Boolean): [User]!
      usersByNames(names: [String!]!, tenant: String!): [User]!
    }
    """
)

_SDL = """
type User @key(fields: "id") @key(fields: "email", resolvable: false) {
  id: ID!
  email: String
  name: String
}
type Review @key(fields: "author { id }") { body: String }
"""

_FEDERATED = build_schema(
    """
    scalar _Any
    type _Service { sdl: String }
    type User { id: ID! email: String name: String }
    type Review { body: String }
    union _Entity = User | Review
    type Query {
      users: [User!]!
      _entities(representations: [_Any!]!): [_Entity]!
      _service: _Service!
    }
    """
)


def _introspected(schema) -> dict:
    result = graphql_sync(schema, INTROSPECTION_QUERY)
    assert not result.errors, result.errors
    assert result.data is not None
    found = result.data["__schema"]
    if schema is _FEDERATED:
        found[ENTITY_KEYS] = entity_keys(_SDL)
    return found


def _table(schema, name: str) -> dict:
    tables, _, _ = map_schema(_introspected(schema), "", "remote", "people")
    return next(t for t in tables if t["field_name"] == name)


# -- detection ----------------------------------------------------------------------------------


def test_a_prisma_where_filter_with_in_is_a_fetch_by_that_column():
    assert key_fetches(_introspected(_PRISMA), _table(_PRISMA, "users")) == {
        "id": {
            "style": "filter_in",
            "field": "users",
            "arg": "where",
            "arg_type": "UserWhereInput",
            "key": "id",
            "op": "in",
        }
    }  # name's filter takes no list


def test_a_postgraphile_connection_filter_with_in_is_a_fetch_by_that_column():
    table = _table(_POSTGRAPHILE, "allUsers")
    assert table["rows_path"] == ["nodes"]
    # The condition takes one value per column; the filter takes a list.
    assert key_fetches(_introspected(_POSTGRAPHILE), table) == {
        "id": {
            "style": "filter_in",
            "field": "allUsers",
            "arg": "filter",
            "arg_type": "UserFilter",
            "key": "id",
            "op": "in",
        }
    }


def test_a_plural_field_taking_a_list_of_a_column_is_a_fetch_by_that_column():
    assert key_fetches(_introspected(_PLURAL), _table(_PLURAL, "users")) == {
        "id": {
            "style": "ids",
            "field": "usersByIds",
            "arg": "ids",
            "arg_type": "[Int!]!",
            "on": None,
        },
        # Its other argument optional; usersByNames requires a tenant, so is not one.
        "email": {
            "style": "ids",
            "field": "usersByEmails",
            "arg": "emails",
            "arg_type": "[String!]!",
            "on": None,
        },
    }


def test_a_federated_entity_is_fetched_by_its_resolvable_key_through_entities():
    assert key_fetches(_introspected(_FEDERATED), _table(_FEDERATED, "users")) == {
        "id": {
            "style": "entities",
            "field": "_entities",
            "arg": "representations",
            "arg_type": "[_Any!]!",
            "on": "User",
            "key": "id",
        }
    }  # email's key is not resolvable here


def test_an_entity_key_is_read_from_the_subgraph_sdl():
    assert entity_keys(_SDL) == {"User": ["id"], "Review": ["author { id }"]}


def test_a_federated_type_without_its_keys_read_has_no_entities_fetch():
    schema = _introspected(_FEDERATED)
    del schema[ENTITY_KEYS]
    assert key_fetches(schema, _table(_FEDERATED, "users")) == {}


@pytest.mark.asyncio
@respx.mock
async def test_introspecting_a_subgraph_reads_its_entity_keys_from_its_sdl():
    import provisa.api.app  # noqa: F401  -- the deployment shape the egress hooks read

    def _answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        result = graphql_sync(_FEDERATED, body["query"], root_value=_ROOT)
        assert not result.errors, result.errors
        return httpx.Response(200, json={"data": result.data})

    route = respx.post(_URL).mock(side_effect=_answer)
    schema = await introspect_schema(_URL)
    assert schema[ENTITY_KEYS] == {"User": ["id"], "Review": ["author { id }"]}
    assert route.call_count == 2


# -- the fetch ----------------------------------------------------------------------------------


def _user(i: int, typename: str = "User") -> dict:
    email, name = _USERS[i]
    return {"id": i, "email": email, "name": name, "__typename": typename}


def _known(values) -> list[int]:
    # The remote answers in an order of its own: the batch is matched by key, not position.
    return sorted((int(v) for v in values if int(v) in _USERS), reverse=True)


def _users(_info, where=None, take=None, limit=None):
    keys = ((where or {}).get("id") or {}).get("in")
    return [_user(i) for i in _known(_USERS if keys is None else keys)]


def _all_users(_info, first=None, after=None, condition=None, filter=None):
    keys = ((filter or {}).get("id") or {}).get("in")
    nodes = [_user(i) for i in _known(_USERS if keys is None else keys)]
    return {
        "nodes": nodes,
        "totalCount": len(nodes),
        "pageInfo": {"hasNextPage": False, "endCursor": None},
    }


def _users_by_ids(_info, ids):
    return [_user(int(i)) if int(i) in _USERS else None for i in reversed(ids)]


def _users_by_emails(_info, emails, includeDeleted=None):
    by_email = {e: i for i, (e, _) in _USERS.items()}
    return [_user(by_email[e]) for e in emails if e in by_email]


def _entities(_info, representations):
    assert all(r["__typename"] == "User" for r in representations)
    return [_user(int(r["id"])) if int(r["id"]) in _USERS else None for r in representations][::-1]


_ROOT = SimpleNamespace(
    users=_users,
    allUsers=_all_users,
    usersByIds=_users_by_ids,
    usersByEmails=_users_by_emails,
    _entities=_entities,
    _service={"sdl": _SDL},
)


class _Remote:
    """The remote, executing ``schema``; every request it is sent is kept."""

    def __init__(self, schema) -> None:
        self.schema = schema
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        result = graphql_sync(
            self.schema, body["query"], root_value=_ROOT, variable_values=body.get("variables")
        )
        assert not result.errors, result.errors
        return httpx.Response(200, json={"data": result.data})


@pytest.fixture(autouse=True)
def _deployment_shape():
    """The API layer says at import what deployment this is, which the fetch's egress hooks
    read (security.sandbox_egress)."""
    import provisa.api.app  # noqa: F401


_CASES = [
    (_PRISMA, "users", "id", [3, 9, 1], {"where": {"id": {"in": [3, 9, 1]}}}),
    # A connection's rows are read as its first page (the batch is at most one).
    (
        _POSTGRAPHILE,
        "allUsers",
        "id",
        [3, 9, 1],
        {"filter": {"id": {"in": [3, 9, 1]}}, "pageCursor": None},
    ),
    (_PLURAL, "users", "id", [3, 9, 1], {"ids": [3, 9, 1]}),
    (
        _PLURAL,
        "users",
        "email",
        ["edsger@x.org", "nobody@x.org", "ada@x.org"],
        {"emails": ["edsger@x.org", "nobody@x.org", "ada@x.org"]},
    ),
    (
        _FEDERATED,
        "users",
        "id",
        ["3", "9", "1"],
        {
            "representations": [
                {"__typename": "User", "id": "3"},
                {"__typename": "User", "id": "9"},
                {"__typename": "User", "id": "1"},
            ]
        },
    ),
]
_IDS = ["prisma where in", "postgraphile filter in", "usersByIds", "usersByEmails", "_entities"]


def _loaded(schema, field: str):
    """A keyed loader over a registration of ``field``'s table as its registration stores it."""
    from provisa.events.source_loader import make_graphql_remote_keyed_loader

    table = _table(schema, field)
    table["by_keys"] = key_fetches(_introspected(schema), table)
    state = SimpleNamespace(
        graphql_remote_sources=held_remote(
            {"remote": {"url": _URL, "auth": None, "tables": [table]}}
        ),
        config=SimpleNamespace(graphql_remote=SimpleNamespace(max_list_items=100)),
    )
    return (
        make_graphql_remote_keyed_loader(state),
        SimpleNamespace(id="remote"),
        SimpleNamespace(
            table_name=table["sql_name"],
            columns=[
                SimpleNamespace(
                    name=c["name"],
                    data_type=c["type"],
                    native_filter_type=None,
                    gql_selection=None,
                    missing_at_source=False,
                )
                for c in table["columns"]
            ],
        ),
    )


def _expected(key: str, values: list) -> list[tuple]:
    by = {str(_user(i)[key]): i for i in _USERS}
    return sorted((str(v), _USERS[by[str(v)]][1]) for v in values if str(v) in by)


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize(("schema", "field", "key", "values", "variables"), _CASES, ids=_IDS)
async def test_the_keyed_loader_fetches_a_list_of_keys_in_one_request(
    schema, field, key, values, variables
):
    remote = _Remote(schema)
    respx.post(_URL).mock(side_effect=remote)
    load, source, table = _loaded(schema, field)
    rows = await load(source, table, [key], [(v,) for v in values])
    assert sorted((str(r[key]), r["name"]) for r in rows) == _expected(key, values)
    (sent,) = remote.requests
    assert sent["variables"] == variables


def _config(schema) -> dict:
    return {
        "url": _URL,
        "auth": None,
        "namespace": "",
        "schema": _introspected(schema),
        "max_object_depth": 5,
        "max_list_depth": 2,
        "max_list_items": 100,
        "max_rows": 10_000,
        "loader_batch": 100,
        "field_overrides": None,
    }


@pytest.mark.parametrize(("schema", "field", "key", "values", "variables"), _CASES, ids=_IDS)
def test_a_generated_tables_loader_batch_maps_each_answer_to_its_key(
    tmp_path, schema, field, key, values, variables
):
    """The built-in code source's loader, served by Provisa's Rust worker (REQ-2267): one
    request a batch, each key answered with the rows that carry it."""
    from tests.graphql_worker import Served, remote_graphql

    remote = _Remote(schema)

    def answer(body: dict):
        remote.requests.append(body)
        result = graphql_sync(
            schema, body["query"], root_value=_ROOT, variable_values=body.get("variables")
        )
        assert not result.errors, result.errors
        return 200, {"data": result.data}, {}

    with remote_graphql(answer) as served_at:
        plan = gd.plan({**_config(schema), "url": served_at.url})
        name = _table(schema, field)["sql_name"]
        table = plan.tables[name]
        # The code source's loader key is id where the table has an id fetch.
        keyed = gd.Plan(plan.config, {name: gd.Table(**{**table.__dict__, "key": key,
                                                       "key_fetch": key_fetches(
                                                           plan.config["schema"],
                                                           _table(schema, field))[key]})})  # fmt: skip
        served = Served(tmp_path, keyed)
        try:
            answered = served.loaded(name, {f"h{v}": {key: v} for v in values})
        finally:
            served.stop()
    (sent,) = remote.requests
    assert sent["variables"] == variables
    expected = dict(_expected(key, values))
    for v in values:
        rows = answered[f"h{v}"]
        assert [r["name"] for r in rows] == ([expected[str(v)]] if str(v) in expected else [])


def test_each_style_selects_the_type_where_the_field_answers_a_union():
    from provisa.graphql_remote.by_keys import key_request

    fetch = key_fetches(_introspected(_FEDERATED), _table(_FEDERATED, "users"))["id"]
    variables, selections = key_request(fetch, ["1"], ["id", "name"])
    assert selections == ["... on User { id name }"]
    assert variables == {"representations": [{"__typename": "User", "id": "1"}]}
