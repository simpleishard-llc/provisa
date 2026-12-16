# Copyright (c) 2026 Kenneth Stott
# Canary: c45dab7b-9d1d-43fd-b6d6-c4d581e626c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2100: a gRPC source recognizes a method whose request has a repeated field of the key and
whose response has a repeated message of the row type (BatchGet and List with filter
conventions), read off the proto when its tables are mapped and kept with the table's spec. A
join's keys are fetched a batch at a time, a batch at most one page, and each answer is matched to
its keys by its rows' key values."""

# Requirements: REQ-2100, REQ-1865

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.grpc_remote.by_keys import (
    PAGE_SIZE,
    batches,
    key_fetches,
    key_request,
    rows_by_key,
)
from provisa.grpc_remote.loader import parse_proto_text
from provisa.grpc_remote.mapper import map_proto
from tests.bound_statements import held_remote

PROTO = """
syntax = "proto3";
package shop.by_keys;

message Order { int64 id = 1; string customer = 2; double total = 3; }
message GetOrderRequest { int64 id = 1; }
message BatchGetOrdersRequest { repeated int64 ids = 1; }
message BatchGetOrdersResponse { repeated Order orders = 1; }
message ListOrdersRequest { repeated int64 order_ids = 1; int32 page_size = 2; string page_token = 3; }
message ListOrdersResponse { repeated Order orders = 1; string next_page_token = 2; }

message Customer { string name = 1; string email = 2; }
message GetCustomerRequest { string name = 1; }
message ListCustomersRequest { repeated string names = 1; int32 page_size = 2; string page_token = 3; }
message ListCustomersResponse { repeated Customer customers = 1; string next_page_token = 2; }

message Item { string sku = 1; string title = 2; }
message GetItemRequest { string sku = 1; }
message StreamItemsRequest { repeated string skus = 1; }

message Tag { int64 id = 1; string label = 2; }
message GetTagRequest { int64 id = 1; }
message TagsByIdRequest { repeated string ids = 1; }
message TagsResponse { repeated Tag tags = 1; }

service Shop {
  rpc GetOrder (GetOrderRequest) returns (Order);
  rpc ListOrders (ListOrdersRequest) returns (ListOrdersResponse);
  rpc BatchGetOrders (BatchGetOrdersRequest) returns (BatchGetOrdersResponse);
  rpc GetCustomer (GetCustomerRequest) returns (Customer);
  rpc ListCustomers (ListCustomersRequest) returns (ListCustomersResponse);
  rpc GetItem (GetItemRequest) returns (Item);
  rpc StreamItems (StreamItemsRequest) returns (stream Item);
  rpc GetTag (GetTagRequest) returns (Tag);
  rpc FindTags (TagsByIdRequest) returns (TagsResponse);
}
"""


def _queries() -> dict:
    queries, _ = map_proto(parse_proto_text(PROTO), "", "shop", "d")
    return {q.method: q for q in queries}


# -- detection ------------------------------------------------------------------------------


def test_a_batch_get_method_is_the_row_types_fetch_by_its_key():
    fetch = _queries()["GetOrder"].by_keys["id"]
    assert fetch == {
        "method": "BatchGetOrders",
        "full_method_path": "/shop.by_keys.Shop/BatchGetOrders",
        "input_message": "BatchGetOrdersRequest",
        "output_message": "BatchGetOrdersResponse",
        "server_streaming": False,
        "arg": "ids",
        "rows_field": "orders",
        "page_size_field": None,
        "key": "id",
    }


def test_a_batch_get_is_preferred_to_a_list_with_a_filter_on_the_same_key():
    # ListOrders also takes a list of Order ids (order_ids) and answers a list of orders: the
    # BatchGet, declared after it, is the one used.
    assert list(_queries()["GetOrder"].by_keys) == ["id"]
    assert _queries()["GetOrder"].by_keys["id"]["method"] == "BatchGetOrders"


def test_a_list_with_a_repeated_filter_on_the_key_sends_its_page_size():
    fetch = _queries()["GetCustomer"].by_keys["name"]
    assert (fetch["method"], fetch["arg"], fetch["rows_field"], fetch["page_size_field"]) == (
        "ListCustomers",
        "names",
        "customers",
        "page_size",
    )


def test_a_list_keyed_by_the_type_and_column_name_is_recognized():
    proto = parse_proto_text(PROTO.replace("rpc BatchGetOrders", "rpc Unused"))
    del proto["messages"]["BatchGetOrdersRequest"]
    fetch = key_fetches(proto, "Order")["id"]
    assert (fetch["method"], fetch["arg"]) == ("ListOrders", "order_ids")


def test_a_server_stream_of_the_row_type_is_recognized():
    fetch = _queries()["GetItem"].by_keys["sku"]
    assert (fetch["method"], fetch["server_streaming"], fetch["rows_field"]) == (
        "StreamItems",
        True,
        None,
    )


def test_a_list_of_another_type_than_the_keys_is_not_a_fetch():
    # FindTags takes repeated string ids, but Tag.id is an int64.
    assert _queries()["GetTag"].by_keys == {}


def test_a_list_wrapper_table_has_no_fetch_by_key():
    # ListOrders' rows are its answer message: no method answers a list of those.
    assert _queries()["ListOrders"].by_keys == {}


def test_a_client_streaming_method_is_not_a_fetch():
    proto = parse_proto_text(
        PROTO.replace(
            "rpc BatchGetOrders (BatchGetOrdersRequest)",
            "rpc BatchGetOrders (stream BatchGetOrdersRequest)",
        ).replace("rpc ListOrders", "rpc Unused")
    )
    del proto["messages"]["ListOrdersRequest"]
    assert key_fetches(proto, "Order") == {}


# -- the request ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pb2(tmp_path_factory):
    from provisa.grpc_remote.executor import load_stubs
    from provisa.grpc_remote.loader import compile_proto_stubs

    out = tmp_path_factory.mktemp("by_keys")
    pb2_path, _ = compile_proto_stubs(PROTO, proto_name="by_keys_shop", out_dir=str(out))
    return load_stubs(pb2_path)


def test_the_request_carries_the_keys_in_the_repeated_field(pb2):
    request = key_request(pb2, _queries()["GetOrder"].by_keys["id"], [3, 1, 2])
    assert type(request).__name__ == "BatchGetOrdersRequest"
    assert list(request.ids) == [3, 1, 2]


def test_the_request_asks_for_a_page_the_size_of_the_batch(pb2):
    request = key_request(pb2, _queries()["GetCustomer"].by_keys["name"], ["ann", "bo"])
    assert list(request.names) == ["ann", "bo"]
    assert request.page_size == 2


def test_batches_are_at_most_the_page_size():
    assert batches([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]
    with pytest.raises(ValueError):
        batches([1], 0)


# -- answers mapped to keys -----------------------------------------------------------------


def test_answers_in_reverse_order_are_matched_by_each_rows_key():
    # An int64 key is a string in the message's JSON form; each row carries it as it was asked.
    rows = [
        {"id": "3", "customer": "c"},
        {"id": "9", "customer": "not asked"},
        {"id": "1", "customer": "a"},
    ]
    assert rows_by_key([1, 2, 3], rows, "id") == {
        1: [{"id": 1, "customer": "a"}],
        2: [],
        3: [{"id": 3, "customer": "c"}],
    }


# -- the keyed loader: a join's keys a batch at a time --------------------------------------


class _Channel:
    """A remote answering BatchGetOrders with the orders of the ids asked, in reverse order."""

    def __init__(self, pb2):
        self.pb2 = pb2
        self.asked: list[list[int]] = []

    def unary_unary(self, path, request_serializer, response_deserializer):
        assert path == "/shop.by_keys.Shop/BatchGetOrders"

        async def call(request):
            ids = list(request.ids)
            self.asked.append(ids)
            orders = [self.pb2.Order(id=i, customer=f"c{i}") for i in reversed(ids)]
            wire = self.pb2.BatchGetOrdersResponse(orders=orders).SerializeToString()
            return response_deserializer(wire)

        return call


def _table(page_size: int | None):
    from provisa.core.paging import PaginationConfig

    return SimpleNamespace(
        table_name="Shop__GetOrder",
        columns=[SimpleNamespace(name="id"), SimpleNamespace(name="customer")],
        pagination=None
        if page_size is None
        else PaginationConfig(type="cursor", page_size=page_size),
    )


async def test_the_keyed_loader_fetches_a_page_of_keys_per_call(pb2, monkeypatch):
    from provisa.events.source_loader import make_grpc_remote_keyed_loader

    channel = _Channel(pb2)
    monkeypatch.setattr("provisa.grpc_remote.executor.channel_for", lambda _reg: channel)
    reg = {"namespace": "", "pb2": pb2, "queries": [_queries()["GetOrder"]]}
    load = make_grpc_remote_keyed_loader(
        SimpleNamespace(grpc_remote_sources=held_remote({"shop": reg}))
    )
    rows = await load(SimpleNamespace(id="shop"), _table(2), ["id"], [(5,), (7,), (6,), (5,)])
    assert channel.asked == [[5, 7], [6]]
    assert rows == [
        {"id": 5, "customer": "c5"},
        {"id": 7, "customer": "c7"},
        {"id": 6, "customer": "c6"},
    ]


async def test_a_table_with_no_paging_of_its_own_is_read_at_the_default_page(pb2, monkeypatch):
    from provisa.events.source_loader import make_grpc_remote_keyed_loader

    channel = _Channel(pb2)
    monkeypatch.setattr("provisa.grpc_remote.executor.channel_for", lambda _reg: channel)
    reg = {"namespace": "", "pb2": pb2, "queries": [_queries()["GetOrder"]]}
    load = make_grpc_remote_keyed_loader(
        SimpleNamespace(grpc_remote_sources=held_remote({"shop": reg}))
    )
    keys = [(i,) for i in range(PAGE_SIZE + 1)]
    await load(SimpleNamespace(id="shop"), _table(None), ["id"], keys)
    assert [len(batch) for batch in channel.asked] == [PAGE_SIZE, 1]


async def test_a_table_without_a_fetch_by_its_key_is_refused_by_name(pb2):
    from provisa.events.source_loader import UnsupportedSourceFetch, make_grpc_remote_keyed_loader

    reg = {"namespace": "", "pb2": pb2, "queries": [_queries()["GetTag"]]}
    load = make_grpc_remote_keyed_loader(
        SimpleNamespace(grpc_remote_sources=held_remote({"shop": reg}))
    )
    table = SimpleNamespace(table_name="Shop__GetTag", columns=[], pagination=None)
    with pytest.raises(UnsupportedSourceFetch, match="no method returning its rows"):
        await load(SimpleNamespace(id="shop"), table, ["id"], [(1,)])


# -- kept with the table's spec -------------------------------------------------------------


async def test_registering_a_table_keeps_its_fetches_on_the_sources_row():
    from provisa.api.admin.grpc_remote_router import remember_key_fetches
    from provisa.grpc_remote.by_keys import BY_KEYS, TABLE_SPECS_KEY

    by_keys = _queries()["GetOrder"].by_keys
    written: list = []

    class _Conn:
        async def execute_core(self, stmt):
            result = MagicMock()
            result.fetchone.return_value = SimpleNamespace(mapping={"other": 1})
            written.append(stmt)
            return result

    await remember_key_fetches(_Conn(), "shop", "Shop__GetOrder", by_keys)
    update = written[-1]
    assert update.compile().params["mapping"] == {
        "other": 1,
        TABLE_SPECS_KEY: {"Shop__GetOrder": {BY_KEYS: by_keys}},
    }
