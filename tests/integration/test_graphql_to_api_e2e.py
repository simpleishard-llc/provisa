# Copyright (c) 2026 Kenneth Stott
# Canary: 57d41918-d202-4127-9e4d-9e89157c5931
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""E2E: a GraphQL query and the gRPC, JSON:API, REST and OData requests it opens as
answer the same rows on the demo model (REQ-062, SEE IT IN; REQ-2136, OPEN AS QUERY).

The ``test`` instance: the smoke check's isolated instance of the default demo, as in
test_sql_to_api_joins_e2e.py.
"""

# Requirements: REQ-062, REQ-1929, REQ-2136

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from graphql import FieldNode, OperationDefinitionNode, SelectionSetNode, parse

from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import Instance

# isolated: the instance is the smoke check's, which writes the demo's files and owns its ports.
pytestmark = [pytest.mark.integration, pytest.mark.isolated]

_ROLE = {"X-Provisa-Role": "org_admin"}
_TIMEOUT = 120.0

_COMPILE = "mutation($input: CompileQueryInput!) { compileQuery(input: $input) { rootField apis } }"


@pytest.fixture(scope="module")
def instance() -> Iterator[Instance]:
    yield from smoke.instance.__wrapped__()


def _answer(resp: httpx.Response) -> Any:
    assert resp.status_code == 200, resp.text[:2000]
    return resp.json()


def _post(inst: Instance, path: str, body: dict[str, Any]) -> Any:
    url = f"{inst.url}{path}"
    answer = _answer(httpx.post(url, json=body, headers=_ROLE, timeout=_TIMEOUT))
    assert not (isinstance(answer, dict) and answer.get("errors")), answer
    return answer


def _plain(name: str) -> str:
    """A field's name whatever the spelling of the API it is served by."""
    return name.replace("_", "").lower()


class _AnyOrder(list):
    """Related rows the query gives no order: an engine promises none."""


def _asked(value: Any, selection: SelectionSetNode | None) -> Any:
    """What GraphQL answered, each object keyed by its fields' own names, whatever their alias."""
    if isinstance(value, list):
        return [_asked(v, selection) for v in value]
    if selection is None or value is None:
        return value
    out = {}
    for node in selection.selections:
        assert isinstance(node, FieldNode)
        key = node.alias.value if node.alias else node.name.value
        held = _asked(value[key], node.selection_set)
        ordered = any(a.name.value == "order_by" for a in node.arguments)
        out[_plain(node.name.value)] = (
            _AnyOrder(held) if isinstance(held, list) and not ordered else held
        )
    return out


def _resolved(resource: dict[str, Any], included: dict[tuple[str, str], Any]) -> Any:
    """A JSON:API resource as its attributes, with the included resources its relationships link;
    a relationship the request does not include names its resources and holds none of them."""

    def linked(identifier: dict[str, Any] | None) -> Any:
        found = identifier and included.get((identifier["type"], identifier["id"]))
        return _resolved(found, included) if found else identifier

    out = {"id": resource["id"], **resource["attributes"]}
    for name, held in resource.get("relationships", {}).items():
        if "data" in held:
            data = held["data"]
            out[name] = [linked(i) for i in data] if isinstance(data, list) else linked(data)
    return out


def _same(asked: Any, answered: Any, at: str = "") -> None:
    """``answered`` holds what ``asked`` does; it may hold more of a row."""
    if isinstance(asked, dict):
        assert isinstance(answered, dict), (at, asked, answered)
        held = {_plain(k): v for k, v in answered.items()}
        for name, value in asked.items():
            if value is None:
                assert held.get(name) is None, (at, name, held)
            else:
                assert name in held, (at, name, sorted(held))
                _same(value, held[name], f"{at}.{name}")
    elif isinstance(asked, list):
        assert isinstance(answered, list) and len(answered) == len(asked), (at, asked, answered)
        if isinstance(asked, _AnyOrder):
            asked, answered = (
                sorted(rows, key=lambda r: str(r["id"])) for rows in (asked, answered)
            )
        for i, (a, b) in enumerate(zip(asked, answered, strict=True)):
            _same(a, b, f"{at}[{i}]")
    elif at.rpartition(".")[2] == "id":
        assert str(answered) == str(asked), (at, asked, answered)  # a resource's id is a string
    else:
        assert answered == asked, (at, asked, answered)


#: Each query of the shelter's assignments (ROOT), and its variables.
_QUERIES: dict[str, tuple[str, dict[str, Any]]] = {
    "nested": (
        "{ ROOT(order_by: [{id: asc}]) "
        "{ id breedName breed { name pets { id name } } employee { id lastName } } }",
        {},
    ),
    "filtered": (
        "{ ROOT(where: {breedName: {is_null: false}, _not: {id: {eq: 2}}, "
        "_or: [{id: {lt: 4}}, {employee: {id: {gt: 2}}}]}, order_by: [{id: asc}]) "
        "{ id breedName } }",
        {},
    ),
    "sorted_by_a_related_field": (
        "{ ROOT(order_by: [{employee: {lastName: desc_nulls_last}}, {id: asc}]) "
        "{ id employee { id lastName } } }",
        {},
    ),
    "paged": ("{ ROOT(order_by: [{id: desc}], limit: 3, offset: 2) { id } }", {}),
    "related_rows_filtered_sorted_and_paged": (
        "{ ROOT(order_by: [{id: asc}], limit: 5) "
        "{ id breed { name pets(where: {id: {gt: 1}}, order_by: [{id: desc}], limit: 1) "
        "{ id name } } } }",
        {},
    ),
    "variables": (
        "query Q($from: Int!, $n: Int = 2) "
        "{ ROOT(where: {id: {gte: $from}}, order_by: [{id: asc}], limit: $n) { id } }",
        {"from": 2},
    ),
    "aliases": (
        "{ work: ROOT(order_by: [{id: asc}], limit: 4) "
        "{ key: id kind: breedName who: employee { key: id called: lastName } } }",
        {},
    ),
}


#: The queries OData has no request for: it filters and sorts rows by their own columns only.
_NOT_ODATA = {"filtered": "employee", "sorted_by_a_related_field": "employee.lastName"}


@pytest.mark.parametrize(
    ("surface", "name"),
    [
        (surface, name)
        for surface in ("grpc", "jsonapi", "rest", "odata")
        for name in _QUERIES
        if surface != "odata" or name not in _NOT_ODATA
    ],
)
def test_a_query_opens_as_a_request_that_answers_its_rows(instance, name, surface):
    # Asked again, a read is answered by what the first one kept (REQ-2404).
    for _ in range(3):
        _opens_as_a_request_that_answers_its_rows(instance, name, surface)


@pytest.mark.parametrize("name", _NOT_ODATA)
def test_a_query_odata_has_no_request_for_names_the_part(instance, name):
    _query, _rows, apis = _compiled(instance, name)
    assert apis["odata"]["query"] is None
    assert apis["odata"]["clause"] == _NOT_ODATA[name]


def _compiled(instance: Instance, name: str) -> tuple[FieldNode, Any, dict[str, Any]]:
    """A query's root field, the rows GraphQL answers it, and its requests on the other APIs."""
    converted = _post(instance, "/data/sql/convert", {"sql": "SELECT id FROM shelter.assignments"})
    (operation,) = parse(converted["graphql"]["query"]).definitions
    assert isinstance(operation, OperationDefinitionNode)
    (field,) = operation.selection_set.selections
    assert isinstance(field, FieldNode)
    text, variables = _QUERIES[name]
    query = text.replace("ROOT", field.name.value)

    (operation,) = parse(query).definitions
    assert isinstance(operation, OperationDefinitionNode)
    (root,) = operation.selection_set.selections
    assert isinstance(root, FieldNode)
    body = {"query": query, "variables": variables}
    (rows,) = _post(instance, "/data/graphql", body)["data"].values()
    compiled = _post(
        instance,
        "/admin/graphql",
        {"query": _COMPILE, "variables": {"input": {"role": "org_admin", **body}}},
    )
    (plan,) = compiled["data"]["compileQuery"]
    return root, rows, plan["apis"]


def _opens_as_a_request_that_answers_its_rows(instance: Instance, name: str, surface: str) -> None:
    root, rows, apis = _compiled(instance, name)
    asked = _asked(rows, root.selection_set)
    assert asked, "the query answers no row, so it tells no two requests apart"
    request = apis[surface]
    assert request["query"] is not None, request
    if surface == "grpc":
        call = request["query"]
        message = "".join(
            part[:1].upper() + part[1:] for part in call["root_field"].split("_") if part
        )
        answered = _post(instance, f"/data/grpc/{message}", call["body"])
    elif surface == "rest":
        url = f"{instance.url}{request['query'].removeprefix('GET ')}"
        answered = _answer(httpx.get(url, headers=_ROLE, timeout=_TIMEOUT))["data"]
    elif surface == "odata":
        url = f"{instance.url}{request['query']}"
        answered = _answer(httpx.get(url, headers=_ROLE, timeout=_TIMEOUT))["value"]
    else:
        url = f"{instance.url}{request['query']}"
        document = _answer(httpx.get(url, headers=_ROLE, timeout=_TIMEOUT))
        included = {(r["type"], r["id"]): r for r in document.get("included", [])}
        answered = [_resolved(r, included) for r in document["data"]]
    _same(asked, answered)
