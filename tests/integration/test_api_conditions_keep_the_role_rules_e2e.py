# Copyright (c) 2026 Kenneth Stott
# Canary: 8a0f5c1e-64d7-4b39-9e52-c7d13fa8b046
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A condition, an order and a relationship's arguments given to REST, JSON:API and gRPC tell a role
no more than GraphQL tells it (REQ-1929, REQ-039, REQ-531, REQ-740, REQ-041).

One real server: tickets, each owned by a person, and the person's tickets back. Four roles:

* ``org_admin`` -- reads everything: what each request answers with no rule in its way;
* ``blind``     -- is not served a ticket's price nor a person's salary;
* ``masked``    -- reads both as NULL;
* ``eastern``   -- reads the tickets and the people of the east only.

Each request is written by hand for each API, gRPC's over its native server and over HTTP both. Its
answer is the one stated here, and GraphQL's to the same role. Each is asked three times, the roles
in turn: an answer kept for one (REQ-2404) is never another's."""

# Requirements: REQ-1929, REQ-039, REQ-531, REQ-740, REQ-041

from __future__ import annotations

import functools
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import pytest
import sqlalchemy as sa

from tests.integration.test_row_filter_every_transport import _http
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))

_ADMIN, _BLIND, _MASKED, _EASTERN = "org_admin", "blind", "masked", "eastern"
_NEW = [_BLIND, _MASKED, _EASTERN]
_EVERYONE = [_ADMIN, *_NEW]
_NOT_BLIND = [_ADMIN, _MASKED, _EASTERN]

# id, name, salary, region
_PEOPLE = [(1, "ann", 300, "east"), (2, "bob", 100, "west"), (3, "cat", 200, "east")]
# id, owner, price, region: neither the prices nor the owners' salaries are in the order of the ids
_TICKETS = [
    (1, 1, 50, "east"),
    (2, 2, 10, "east"),
    (3, 3, 40, "east"),
    (4, 1, 20, "west"),
    (5, 3, 30, "east"),
]
_RELATED = {"tickets": "owner", "people": "filed"}


class Refused(Exception):
    """A request the server refuses, by what it said."""


REFUSED = "refused"


@dataclass(frozen=True)
class Read:
    """A request in no API's form. ``sort``: each field's dot-path and its direction. ``args``: the
    arguments of the rows themselves (``""``) and of a relationship, by its name. ``by``: the
    columns a group-by groups by. ``count``: the number of rows alone."""

    root: str
    where: dict[str, Any] | None = None
    sort: tuple[tuple[str, str], ...] = ()
    args: dict[str, dict[str, Any]] = field(default_factory=dict)
    by: str | None = None
    count: bool = False


# ── Each API's form of a read, and its answer: [(id, related ids)], the groups' keys, or a count ──


def _said(status: int, body: str) -> Any:
    """The answer, or its refusal less what differs each time by itself."""
    said = json.loads(body)
    if status == 200 and not (isinstance(said, dict) and said.get("errors")):
        return said
    assert status < 500, (status, body)
    if isinstance(said, dict):
        said.pop("extensions", None)
        said.pop("request_id", None)
    raise Refused(json.dumps(said, sort_keys=True))


def _related(value: Any) -> Any:
    """The ids of a row's related row or rows, as numbers; None where there is none."""
    if isinstance(value, list):
        return [int(v["id"]) for v in value]
    return None if value is None else int(value["id"])


def _rows(read: Read, rows: list[dict[str, Any]]) -> list[tuple[int, Any]]:
    return [(int(r["id"]), _related(r[_RELATED[read.root]])) for r in rows]


def _literal(value: Any, key: str = "") -> str:
    """``value`` as GraphQL writes it: a direction and a column's name are enum values."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {_literal(v, k)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_literal(v, key) for v in value) + "]"
    if value in ("asc", "desc", "asc_nulls_last", "desc_nulls_last") or key == "distinct_on":
        return value
    return json.dumps(value)


def _nested(path: str, direction: str) -> dict[str, Any]:
    out: Any = direction
    for name in reversed(path.split(".")):
        out = {name: out}
    return out


def _arguments(args: dict[str, Any]) -> str:
    given = ", ".join(f"{name}: {_literal(value, name)}" for name, value in args.items())
    return f"({given})" if given else ""


def _field_named(boot: WorkerBoot, role: str, name: str) -> str:
    """The root field named ``name`` whatever its domain prefix and its case."""
    query = {"query": "{ __schema { queryType { fields { name } } } }"}
    fields = _said(*_http(boot, role, "POST", "/data/graphql", query))
    names = [f["name"] for f in fields["data"]["__schema"]["queryType"]["fields"]]
    (found,) = [n for n in names if n.lower().replace("_", "") == f"s{name}"]
    return found


def _graphql(boot: WorkerBoot, role: str, read: Read) -> Any:
    args = dict(read.args.get("", {}))
    if read.where is not None:
        args["where"] = read.where
    if read.by:
        args["by"] = [read.by]
        args["order_by"] = [
            _nested(path if path.startswith("aggregate.") else f"groupKey.{path}", direction)
            for path, direction in read.sort
        ]
        root = _field_named(boot, role, f"{read.root}groupby")
        given = _arguments(args).replace(f'by: ["{read.by}"]', f"by: [{read.by}]")
        query = f"{{ {root}{given} {{ groupKey aggregate {{ count }} }} }}"
    elif read.count:
        root = _field_named(boot, role, f"{read.root}aggregate")
        query = f"{{ {root}{_arguments(args)} {{ aggregate {{ count }} }} }}"
    else:
        if read.sort:
            args["order_by"] = [_nested(path, direction) for path, direction in read.sort]
        root, related = _field_named(boot, role, read.root), _RELATED[read.root]
        below = _arguments(read.args.get(related, {}))
        query = f"{{ {root}{_arguments(args)} {{ id {related}{below} {{ id }} }} }}"
    answer = _said(*_http(boot, role, "POST", "/data/graphql", {"query": query}))["data"][root]
    if read.by:
        return [group["groupKey"][read.by] for group in answer]
    return answer["aggregate"]["count"] if read.count else _rows(read, answer)


def _rest(boot: WorkerBoot, role: str, read: Read) -> Any:
    params: dict[str, str] = {}
    if read.where is not None:
        params["where"] = json.dumps(read.where)
    if read.sort:
        params["orderBy"] = json.dumps([{"field": f, "direction": d} for f, d in read.sort])
    if read.args:
        params["fieldArgs"] = json.dumps(read.args)
    if read.by or read.count:
        params["aggregate"] = "count"
        if read.by:
            params["groupBy"] = read.by
    else:
        params["fields"] = f"id,{_RELATED[read.root]}.id"
    path = f"/data/rest/sales/{read.root}?{urlencode(params)}"
    answer = _said(*_http(boot, role, "GET", path))["data"]
    if read.by:
        return [group["groupKey"][read.by] for group in answer]
    if read.count:
        return answer["count"]
    return _rows(read, answer)


def _jsonapi_params(read: Read) -> dict[str, str]:
    params: dict[str, str] = {}
    if read.where is not None:
        params["filter"] = json.dumps(read.where)
    if read.sort:
        params["sort"] = ",".join(
            ("-" if direction.startswith("desc") else "")
            + path
            + (":nulls_last" if direction.endswith("nulls_last") else "")
            for path, direction in read.sort
        )
    if read.args:
        params["fieldArgs"] = json.dumps(read.args)
    if read.by or read.count:
        params["aggregate"] = "count"
        if read.by:
            params["groupBy"] = read.by
    else:
        params["include"] = _RELATED[read.root]
    return params


def _jsonapi(boot: WorkerBoot, role: str, read: Read) -> Any:
    path = f"/data/jsonapi/sales/{read.root}?{urlencode(_jsonapi_params(read))}"
    document = _said(*_http(boot, role, "GET", path))
    if read.count:
        return document["meta"]["aggregate"]["count"]
    answer = document["data"]
    if read.by:
        return [group["attributes"]["groupKey"][read.by] for group in answer]
    related = _RELATED[read.root]
    return [(int(r["id"]), _related(r["relationships"][related]["data"])) for r in answer]


def _grpc_body(read: Read) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if read.where is not None:
        body["where"] = read.where
    if read.args:
        body["field_args"] = read.args
    if read.by:
        body |= {"by": [read.by], "funcs": ["count"], "order_by": []}
        for path, direction in read.sort:
            _, _, aggregate = path.partition("aggregate.")
            func, _, column = (aggregate or f"group_key.{path}").partition(".")
            body["order_by"].append({"func": func, "column": column, "direction": direction})
    elif read.count:
        body["funcs"] = ["count"]
    else:
        body["order_by"] = [{"field": f, "direction": d} for f, d in read.sort]
    return body


def _grpc_suffix(read: Read) -> str:
    kind = "GroupBy" if read.by else "Aggregate" if read.count else ""
    return f"{read.root.capitalize()}{kind}"


def _grpc_http(boot: WorkerBoot, role: str, read: Read) -> Any:
    body = _grpc_body(read)
    if not (read.by or read.count):
        body["read_mask"] = {"paths": ["id", f"{_RELATED[read.root]}.id"]}
    answer = _said(*_http(boot, role, "POST", f"/data/grpc/S{_grpc_suffix(read)}", body))
    if read.by:
        return [group["group_key"][read.by] for group in answer]
    return answer["count"] if read.count else _rows(read, answer)


@functools.cache
def _service(base_url: str, role: str) -> Any:
    from tests.grpc_proto_client import role_descriptor_pool

    return role_descriptor_pool(base_url, role)


def _grpc(boot: WorkerBoot, role: str, read: Read) -> Any:
    import grpc
    from google.protobuf.json_format import ParseDict
    from google.protobuf.message_factory import GetMessageClass

    _pool, service = _service(f"http://127.0.0.1:{boot.ports['http']}", role)
    (method,) = [m for m in service.methods if m.name == f"QueryS{_grpc_suffix(read)}"]
    request = ParseDict(_grpc_body(read), GetMessageClass(method.input_type)())
    related = _RELATED[read.root]
    if not (read.by or read.count):
        request.read_mask.paths.extend(["id", f"{related}.id"])
    with grpc.insecure_channel(f"127.0.0.1:{boot.ports['grpc']}") as channel:
        open_ = channel.unary_unary if read.count else channel.unary_stream
        rpc = open_(
            f"/{service.full_name}/{method.name}",
            request_serializer=type(request).SerializeToString,
            response_deserializer=GetMessageClass(method.output_type).FromString,
        )
        try:
            answer = rpc(request, metadata=(("x-provisa-role", role),), timeout=120)
            if read.count:
                return answer.count
            answer = list(answer)
        except grpc.RpcError as refused:
            said = (grpc.StatusCode.INVALID_ARGUMENT, grpc.StatusCode.PERMISSION_DENIED)
            assert refused.code() in said, (refused.code(), refused.details())
            raise Refused(refused.details()) from refused
    if read.by:
        return [json.loads(group.group_key)[read.by] for group in answer]
    if related == "filed":
        return [(row.id, [below.id for below in row.filed]) for row in answer]
    return [(row.id, row.owner.id if row.HasField("owner") else None) for row in answer]


_APIS: dict[str, Callable[[WorkerBoot, str, Read], Any]] = {
    "rest": _rest,
    "jsonapi": _jsonapi,
    "grpc": _grpc,
    "grpc_http": _grpc_http,
}


# ── The server ────────────────────────────────────────────────────────────────────────────────────


def _column(name: str, data_type: str, visible_to: list[str], **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "data_type": data_type,
        "visible_to": visible_to,
        "is_primary_key": name == "id",
        **more,
    }


_AS_NULL = {
    "masks": [{"to": [_MASKED], "mask": {"type": "constant", "value": None}}, {"mask": None}]
}


def _table(name: str, columns: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "enable_aggregates": True,
        "enable_group_by": True,
        "columns": columns,
    }


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table(
                    "people",
                    [
                        _column("id", "integer", _EVERYONE),
                        _column("name", "varchar", _EVERYONE),
                        _column("salary", "integer", _NOT_BLIND, **_AS_NULL),
                        _column("region", "varchar", _EVERYONE),
                    ],
                ),
                _table(
                    "tickets",
                    [
                        _column("id", "integer", _EVERYONE),
                        _column("owner_id", "integer", _EVERYONE),
                        _column("price", "integer", _NOT_BLIND, **_AS_NULL),
                        _column("region", "varchar", _EVERYONE),
                    ],
                ),
            ],
            "relationships": [
                {
                    "id": "tickets-owner",
                    "source_table_id": "tickets",
                    "source_column": "owner_id",
                    "target_table_id": "people",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": "owner",
                },
                {
                    "id": "people-filed",
                    "source_table_id": "people",
                    "source_column": "id",
                    "target_table_id": "tickets",
                    "target_column": "owner_id",
                    "cardinality": "one-to-many",
                    "graphql_alias": "filed",
                },
            ],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                }
                for role in _NEW
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": table,
                    "role_id": _EASTERN,
                    "filter": "region = 'east'",
                }
                for table in ("people", "tickets")
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for name, columns, rows in (
                ("people", "name text, salary integer, region text", _PEOPLE),
                ("tickets", "owner_id integer, price integer, region text", _TICKETS),
            ):
                conn.execute(
                    sa.text(f"CREATE TABLE public.{name} (id integer PRIMARY KEY, {columns})")
                )
                for row in rows:
                    conn.execute(
                        sa.text(f"INSERT INTO public.{name} VALUES (:a, :b, :c, :d)"),
                        dict(zip("abcd", row, strict=True)),
                    )
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


# ── What each read answers each role ──────────────────────────────────────────────────────────────

_BY_ID = (("id", "asc"),)
_IN_ID_ORDER = [1, 2, 3, 4, 5]


def _ask(api: Callable[[WorkerBoot, str, Read], Any], boot, role: str, read: Read) -> Any:
    try:
        return api(boot, role, read)
    except Refused:
        return REFUSED


def _seen(read: Read, answer: Any) -> Any:
    """What a case states of an answer: each row's related ids where the relationship has arguments,
    the rows' ids where it has none, and a group-by's keys, a count and a refusal as they are."""
    if answer == REFUSED or read.by or read.count:
        return answer
    return dict(answer) if _RELATED[read.root] in read.args else [id_ for id_, _related in answer]


def _holds(boot: WorkerBoot, surface: str, read: Read, expected: dict[str, Any]) -> None:
    for _ in range(3):
        for role, stated in expected.items():
            asked = _ask(_graphql, boot, role, read)
            answered = _ask(_APIS[surface], boot, role, read)
            assert _seen(read, asked) == stated, ("graphql", role, asked)
            assert _seen(read, answered) == stated, (surface, role, answered)
            assert answered == asked, (surface, role)


def _about(rows: Any) -> dict[str, Any]:
    """A read that tells of a withheld value: answered to the role that reads it, refused others."""
    return {_ADMIN: rows, _BLIND: REFUSED, _MASKED: REFUSED}


#: Each condition on a withheld column, by the value it compares it with: one a row has, and what
#: that answers a role that reads the column.
_CONDITIONS: dict[str, tuple[Callable[[str, int], Read], str, int, Any]] = {
    "direct": (
        lambda column, v: Read("tickets", {column: {"gte": v}}, _BY_ID),
        "price",
        40,
        [1, 3],
    ),
    "negated": (
        lambda column, v: Read("tickets", {"_not": {column: {"lt": v}}}, _BY_ID),
        "price",
        40,
        [1, 3],
    ),
    "beside_a_readable_one": (
        lambda column, v: Read(
            "tickets", {"_or": [{"id": {"eq": 1}}, {column: {"eq": v}}]}, _BY_ID
        ),
        "price",
        10,
        [1, 2],
    ),
    "through_a_to_one": (
        lambda column, v: Read("tickets", {"owner": {column: {"gt": v}}}, _BY_ID),
        "salary",
        150,
        [1, 3, 4, 5],
    ),
    "through_a_to_many": (
        lambda column, v: Read("people", {"filed": {column: {"gt": v}}}, _BY_ID),
        "price",
        45,
        [1],
    ),
    "two_relationships_away": (
        lambda column, v: Read("tickets", {"owner": {"filed": {column: {"eq": v}}}}, _BY_ID),
        "price",
        10,
        [2],
    ),
    "on_the_related_rows": (
        lambda column, v: Read(
            "people",
            sort=_BY_ID,
            args={"filed": {"where": {column: {"gt": v}}, "order_by": [{"id": "asc"}]}},
        ),
        "price",
        25,
        {1: [1], 2: [], 3: [3, 5]},
    ),
    "of_a_count": (
        lambda column, v: Read("tickets", {column: {"gte": v}}, count=True),
        "price",
        40,
        2,
    ),
    "on_a_groups_aggregate": (
        lambda column, v: Read(
            "tickets",
            sort=(("region", "asc"),),
            args={"": {"having": {"max": {column: {"gt": v}}}}},
            by="region",
        ),
        "price",
        45,
        ["east"],
    ),
}


@pytest.mark.parametrize("surface", _APIS)
@pytest.mark.parametrize("case", _CONDITIONS)
def test_a_condition_on_a_withheld_column_is_refused(server, case, surface):
    build, column, value, rows = _CONDITIONS[case]
    _holds(server, surface, build(column, value), _about(rows))


@pytest.mark.parametrize("role", [_BLIND, _MASKED])
@pytest.mark.parametrize("surface", _APIS)
@pytest.mark.parametrize("case", _CONDITIONS)
def test_the_refusal_does_not_tell_whether_a_row_has_the_value(server, case, surface, role):
    build, column, value, _rows_of = _CONDITIONS[case]

    def said(name: str, compared: int) -> str:
        with pytest.raises(Refused) as refusal:
            _APIS[surface](server, role, build(name, compared))
        # REST's refusal repeats the condition it was sent.
        return re.sub(rf"\b{compared}\b", "<value>", str(refusal.value))

    held = said(column, value)
    assert said(column, 987654) == held
    if role == _BLIND:
        # A column the role is not served is refused as one that does not exist is.
        assert said("xyzzy", value).replace("xyzzy", column) == held


_ORDERS: dict[str, tuple[Read, dict[str, Any]]] = {
    "direct": (
        Read("tickets", sort=(("price", "asc"), *_BY_ID)),
        {_ADMIN: [2, 4, 5, 3, 1], _BLIND: REFUSED, _MASKED: _IN_ID_ORDER},
    ),
    "through_a_to_one": (
        Read("tickets", sort=(("owner.salary", "asc"), *_BY_ID)),
        {_ADMIN: [2, 3, 5, 1, 4], _BLIND: REFUSED, _MASKED: _IN_ID_ORDER},
    ),
    "of_the_related_rows": (
        Read(
            "people",
            sort=_BY_ID,
            args={"filed": {"order_by": [{"price": "asc"}, {"id": "asc"}], "limit": 1}},
        ),
        {
            _ADMIN: {1: [4], 2: [2], 3: [5]},
            _BLIND: REFUSED,
            _MASKED: {1: [1], 2: [2], 3: [3]},
        },
    ),
    "one_row_of_each_value": (
        Read("tickets", sort=(("price", "asc"), *_BY_ID), args={"": {"distinct_on": ["price"]}}),
        {_ADMIN: [2, 4, 5, 3, 1], _BLIND: REFUSED, _MASKED: [1]},
    ),
    "by_a_groups_aggregate": (
        Read("tickets", sort=(("aggregate.max.price", "asc"), ("region", "asc")), by="region"),
        {_ADMIN: ["west", "east"], _BLIND: REFUSED, _MASKED: ["east", "west"]},
    ),
}


@pytest.mark.parametrize("surface", _APIS)
@pytest.mark.parametrize("case", _ORDERS)
def test_an_order_by_a_withheld_column_tells_nothing_of_it(server, case, surface):
    read, expected = _ORDERS[case]
    _holds(server, surface, read, expected)


_WEST = {"region": {"eq": "west"}}

_RULED: dict[str, tuple[Read, dict[str, Any]]] = {
    "a_related_row_it_may_not_read_matches_nothing": (
        Read("tickets", {"owner": _WEST}, _BY_ID),
        {_ADMIN: [2], _EASTERN: []},
    ),
    "nor_does_its_absence_say_it_is_there": (
        Read("tickets", {"_not": {"owner": _WEST}}, _BY_ID),
        {_ADMIN: [1, 3, 4, 5], _EASTERN: [1, 2, 3, 5]},
    ),
    "one_of_many": (Read("people", {"filed": _WEST}, _BY_ID), {_ADMIN: [1], _EASTERN: []}),
    "two_relationships_away": (
        Read("tickets", {"owner": {"filed": _WEST}}, _BY_ID),
        {_ADMIN: [1, 4], _EASTERN: []},
    ),
    "an_order_reads_it_as_none": (
        Read("tickets", sort=(("owner.name", "desc_nulls_last"), *_BY_ID)),
        {_ADMIN: [3, 5, 2, 1, 4], _EASTERN: [3, 5, 1, 2]},
    ),
    "a_relationships_limit_counts_what_it_may_read": (
        Read("people", sort=_BY_ID, args={"filed": {"order_by": [{"id": "desc"}], "limit": 1}}),
        {_ADMIN: {1: [4], 2: [2], 3: [5]}, _EASTERN: {1: [1], 3: [5]}},
    ),
    "a_relationships_condition": (
        Read("people", sort=_BY_ID, args={"filed": {"where": _WEST}}),
        {_ADMIN: {1: [4], 2: [], 3: []}, _EASTERN: {1: [], 3: []}},
    ),
    "a_count": (
        Read("tickets", _WEST, count=True),
        {_ADMIN: 1, _EASTERN: 0},
    ),
    "groups": (
        Read("tickets", sort=(("region", "asc"),), by="region"),
        {_ADMIN: ["east", "west"], _EASTERN: ["east"]},
    ),
}


@pytest.mark.parametrize("surface", _APIS)
@pytest.mark.parametrize("case", _RULED)
def test_a_roles_row_rules_hold_on_the_related_table(server, case, surface):
    read, expected = _RULED[case]
    _holds(server, surface, read, expected)


@pytest.mark.parametrize("surface", _APIS)
def test_a_count_takes_no_condition_on_a_related_row(server, surface):
    """GraphQL's aggregate takes none, so no API's does, of any role."""
    read = Read("tickets", {"owner": _WEST}, count=True)
    _holds(server, surface, read, dict.fromkeys(_EVERYONE, REFUSED))


def test_a_jsonapi_total_counts_what_the_role_may_read(server):
    """The total is a statement of its own, of the same condition."""

    def total(role: str, where: dict[str, Any]) -> int:
        params = {**_jsonapi_params(Read("tickets", where, _BY_ID)), "page[total]": "true"}
        path = f"/data/jsonapi/sales/tickets?{urlencode(params)}"
        return _said(*_http(server, role, "GET", path))["meta"]["total"]

    for _ in range(3):
        assert total(_ADMIN, {"owner": _WEST}) == 1
        assert total(_EASTERN, {"owner": _WEST}) == 0
        assert total(_ADMIN, {"price": {"gte": 40}}) == 2
        for role in (_BLIND, _MASKED):
            with pytest.raises(Refused):
                total(role, {"price": {"gte": 40}})
