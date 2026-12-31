# Copyright (c) 2026 Kenneth Stott
# Canary: 75dbbcc2-6b62-4019-ba00-48d7dab9a7d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A gRPC source read by Provisa's Rust worker answers as the grpc_remote source's Python client
does (REQ-2491 (5): the same answers, value for value).

Each case reads one table of a real gRPC server on an ephemeral loopback port twice: through the
worker, and through :func:`provisa.grpc_remote.executor.execute_query` (or
:func:`~provisa.grpc_remote.executor.execute_by_keys` for a read by keys), the Python client. The
worker's rows are the table's columns as Arrow gives them back; the Python client's rows are each
message's MessageToDict, each column's value coerced to the column's type as a row of a code
source is (``int``, ``float``, ``str``, the boolean, a JSON value as it is). Both must hold the
same rows, or fail with the same status and words."""

# Requirements: REQ-2491, REQ-2267, REQ-325, REQ-2100
from __future__ import annotations

import asyncio
import math
import threading
from concurrent import futures
from dataclasses import replace
from pathlib import Path
from typing import Any

import grpc
import pyarrow as pa
import pytest

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.grpc_remote import by_keys
from provisa.grpc_remote import code_source as gc
from provisa.grpc_remote.executor import execute_by_keys, execute_query, load_stubs
from provisa.grpc_remote.loader import compile_proto_stubs, parse_proto_text
from provisa.grpc_remote.mapper import map_proto

pytestmark = pytest.mark.unit

PROTO = """
syntax = "proto3";
package provisa.test.grpc_worker;
import "google/protobuf/timestamp.proto";
import "google/protobuf/duration.proto";
import "google/protobuf/struct.proto";
import "google/protobuf/wrappers.proto";
import "google/protobuf/field_mask.proto";
import "google/protobuf/any.proto";

enum Colour { COLOUR_UNSET = 0; RED = 1; GREEN = 2; }

message Inner { string label = 1; sint64 big = 2; repeated int32 nums = 3; }

message Order {
  int64 id = 1;
  string name = 2;
  float price = 3;
  double total = 4;
  bool paid = 5;
  bytes blob = 6;
  Colour colour = 7;
  uint64 huge = 8;
  sint32 delta = 9;
  fixed64 f64 = 10;
  sfixed32 sf32 = 11;
  uint32 u32 = 12;
  optional int32 maybe = 13;
  Inner inner = 14;
  repeated Inner inners = 15;
  map<string, int64> counts = 16;
  map<int32, Inner> by_num = 17;
  repeated string tags = 18;
  google.protobuf.Timestamp at = 19;
  google.protobuf.Duration took = 20;
  google.protobuf.Struct extra = 21;
  google.protobuf.Int64Value wrapped = 22;
  google.protobuf.FieldMask mask = 23;
  google.protobuf.Any any = 24;
  google.protobuf.Value val = 25;
  google.protobuf.ListValue lv = 26;
  oneof choice { string text_choice = 27; int32 num_choice = 28; }
  repeated Colour colours = 29;
  google.protobuf.StringValue sv = 30;
  repeated double doubles = 31;
}

message GetOrderRequest { int64 id = 1; Colour colour = 2; Inner inner = 3; }
message ListOrdersRequest { int32 page_size = 1; repeated int64 ids = 2; }
message ListOrdersResponse { repeated Order orders = 1; string next_page_token = 2; }

service Shop {
  rpc GetOrder (GetOrderRequest) returns (Order);
  rpc ListOrders (ListOrdersRequest) returns (ListOrdersResponse);
  rpc StreamOrders (ListOrdersRequest) returns (stream Order);
  rpc FindMissing (GetOrderRequest) returns (Order);
}
"""

#: The page size that holds a stream open after its rows, until its caller leaves.
HOLD = 999


class Shop:
    """The service: its orders, each request it was sent, and whether a held stream was left."""

    def __init__(self, pb2: Any) -> None:
        self.pb2 = pb2
        self.requests: list[tuple[str, Any]] = []
        self.left = threading.Event()
        self.orders = self._orders()

    def _orders(self) -> list[Any]:
        """The orders, each well-known type set in place: the source's message classes are built
        in a descriptor pool of their own (executor.load_stubs), the process's not theirs."""
        from google.protobuf import duration_pb2

        pb2 = self.pb2
        full = pb2.Order(
            id=1,
            name="one ü",
            price=0.1,
            total=2.5,
            paid=True,
            blob=b"\x00\xffbytes",
            colour=1,  # RED
            huge=2**63 - 1,
            delta=-7,
            f64=2**62,
            sf32=-3,
            u32=4_000_000_000,
            maybe=0,
            inner=pb2.Inner(label="in", big=-(2**62), nums=[1, -2, 3]),
            inners=[pb2.Inner(label="a"), pb2.Inner(nums=[0])],
            counts={"x": 10, "y": -(2**40)},
            by_num={3: pb2.Inner(label="three"), -1: pb2.Inner()},
            tags=["t1", "", "t3"],
            text_choice="chosen",
            colours=[2, 0],  # GREEN, COLOUR_UNSET
            doubles=[0.0, -1.25, 1e300],
        )
        full.at.seconds, full.at.nanos = 1_700_000_000, 123_000_000
        full.took.seconds, full.took.nanos = -3, -500
        full.extra.update({"a": 1.5, "b": [True, None, "x"], "c": {"d": "e"}})
        full.wrapped.value = 0
        full.mask.paths.extend(["a_b.c_d", "x"])
        # Packed from the process's own Duration: a well-known type its default pool holds.
        full.any.Pack(duration_pb2.Duration(seconds=5, nanos=20))
        full.val.number_value = 2.0
        full.lv.extend([1, "two", False])
        full.sv.value = "wrapped"
        sparse = pb2.Order(id=2)
        odd = pb2.Order(
            id=3, name="three", price=float("-inf"), total=float("nan"), colour=7, num_choice=0
        )
        odd.at.seconds = -62_135_596_800
        odd.took.seconds, odd.took.nanos = 12, 1_000
        # Only GetOrder answers it: a message packing one of the source's own types.
        self.unknowable = pb2.Order(id=4)
        self.unknowable.any.Pack(pb2.Inner(label="packed", big=-5))
        return [full, sparse, odd]

    def _of(self, ids: list[int]) -> list[Any]:
        if not ids:
            return list(self.orders)
        return [o for o in reversed(self.orders) if o.id in ids]

    def handler(self) -> grpc.GenericRpcHandler:
        pb2 = self.pb2

        def get_order(request: Any, context: grpc.ServicerContext) -> Any:
            self.requests.append(("GetOrder", request))
            found = [o for o in [*self.orders, self.unknowable] if o.id == request.id]
            if not found:
                context.abort(grpc.StatusCode.NOT_FOUND, f"no order {request.id}")
            return found[0]

        def list_orders(request: Any, context: grpc.ServicerContext) -> Any:
            self.requests.append(("ListOrders", request))
            return pb2.ListOrdersResponse(orders=self._of(list(request.ids)), next_page_token="n")

        def stream_orders(request: Any, context: grpc.ServicerContext) -> Any:
            self.requests.append(("StreamOrders", request))
            try:
                yield from self._of(list(request.ids))
                if request.page_size == HOLD:
                    while context.is_active():
                        threading.Event().wait(0.02)
            finally:
                # A held stream ends only when its caller leaves: the cancel reached the service
                # while it waited, or between two messages (grpcio then closes the generator).
                if request.page_size == HOLD and not context.is_active():
                    self.left.set()

        def find_missing(request: Any, context: grpc.ServicerContext) -> Any:
            self.requests.append(("FindMissing", request))
            context.abort(grpc.StatusCode.NOT_FOUND, "no such order: ü 100%")

        def unary(fn: Any, req: Any, res: Any) -> Any:
            return grpc.unary_unary_rpc_method_handler(
                fn, request_deserializer=req.FromString, response_serializer=res.SerializeToString
            )

        return grpc.method_handlers_generic_handler(
            "provisa.test.grpc_worker.Shop",
            {
                "GetOrder": unary(get_order, pb2.GetOrderRequest, pb2.Order),
                "ListOrders": unary(list_orders, pb2.ListOrdersRequest, pb2.ListOrdersResponse),
                "StreamOrders": grpc.unary_stream_rpc_method_handler(
                    stream_orders,
                    request_deserializer=pb2.ListOrdersRequest.FromString,
                    response_serializer=pb2.Order.SerializeToString,
                ),
                "FindMissing": unary(find_missing, pb2.GetOrderRequest, pb2.Order),
            },
        )


@pytest.fixture
def shop(tmp_path: Path):
    """The compiled proto, the service on a loopback port, and the code source's configuration."""
    out = tmp_path / "stubs"
    out.mkdir()
    pb2_path, _ = compile_proto_stubs(PROTO, proto_name="grpc_worker", out_dir=str(out))
    pb2 = load_stubs(pb2_path)
    served = Shop(pb2)
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
    server.add_generic_rpc_handlers((served.handler(),))
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    plan, pool = gc.proto_plan((out / "grpc_worker.desc").read_bytes())
    proto_dict = parse_proto_text(PROTO)
    config = {
        "server_address": f"127.0.0.1:{port}",
        "tls": False,
        "proto": plan,
        "tables": gc.tables_of(proto_dict, pool, "", {}),
        "loader_batch": by_keys.PAGE_SIZE,
    }
    queries, _ = map_proto(proto_dict, "", "", "", {})
    try:
        yield served, config, {q.method: q for q in queries}, pb2, tmp_path / "code"
    finally:
        server.stop(None)


class Served:
    """A gRPC source's code, written as a save writes it, started in the Rust worker."""

    def __init__(self, directory: Path, config: dict) -> None:
        gc.write_code(directory, config)
        code = gc.GrpcCode.load(directory)
        self.manifest = code.manifest()
        command = code.host_command(directory, self.manifest)
        grant = services.ServiceGrant(org_id="acme", source_id="grpc-src", secrets={})
        self.worker = w.Worker("grpc-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def table(self, name: str, context: dict | None = None, **inputs: Any) -> list[dict]:
        from provisa.codesource.arrow_rows import row_schema, schema_text
        from provisa.codesource.table import landed_context
        from provisa.codesource.worker import ABSENT

        export = self.manifest.export(name)
        names = [p.name for p in export.parameters]
        assert set(inputs) <= set(names), (inputs, names)
        read = {**landed_context(self.manifest, export), **(context or {})}
        batches = self.worker.rows(
            name,
            "table",
            [inputs.get(n, ABSENT) for n in names],
            names,
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=read,
        )
        return [row for batch in batches for row in batch]

    def loaded(self, name: str, keys: dict[str, dict]) -> dict[str, list[dict]]:
        from provisa.codesource.arrow_rows import row_schema, schema_text
        from provisa.codesource.loader import KEY
        from provisa.codesource.table import landed_context
        from provisa.codesource.worker import ABSENT

        export = self.manifest.export(name)
        names = [p.name for p in export.parameters]
        schema = row_schema(self.manifest, export).append(pa.field(KEY, pa.utf8()))
        found: dict[str, list[dict]] = {key: [] for key in keys}
        for batch in self.worker.rows_each(
            name,
            [([ABSENT] * len(names), names)],
            schema=schema_text(schema),
            keyed=True,
            takes=export.takes,
            contexts=[{**landed_context(self.manifest, export), "keys": keys}],
        ):
            for row in batch:
                found[row.pop(KEY)].append(row)
        return found

    def stop(self) -> None:
        self.worker.stop()


def _coerced(value: Any, kind: str) -> Any:
    """``value`` as a code source's column of ``kind`` holds it."""
    if value is None:
        return None
    return {"integer": int, "number": float, "string": str}.get(kind, lambda v: v)(value)


def _typed(rows: list[dict], table: dict) -> list[dict]:
    return [
        {c["name"]: _coerced(r.get(c["name"]), c["type"]) for c in table["columns"]} for r in rows
    ]


def _same_rows(worker: list[dict], python: list[dict]) -> None:
    assert len(worker) == len(python)
    for got, expected in zip(worker, python):
        assert got.keys() == expected.keys()
        for name, value in expected.items():
            held = got[name]
            if isinstance(value, float) and math.isnan(value):
                assert isinstance(held, float) and math.isnan(held), name
            else:
                assert held == value, (name, held, value)


def _python(config: dict, query: Any, pb2: Any, args: dict) -> list[dict]:
    async def run() -> list[dict]:
        async with grpc.aio.insecure_channel(config["server_address"]) as channel:
            return await execute_query(
                channel,
                query.full_method_path,
                pb2,
                query.input_message,
                query.output_message,
                args,
                server_streaming=query.server_streaming,
            )

    return asyncio.run(run())


def _said(raised: BaseException) -> str:
    if isinstance(raised, grpc.aio.AioRpcError):
        return f"AioRpcError: {raised.code().name}: {raised.details()}"
    return f"{type(raised).__name__}: {raised}"


def _both(shop, name: str, method: str, context: dict | None = None, **inputs: Any):
    served_shop, config, queries, pb2, directory = shop
    served = Served(directory, config)
    try:
        try:
            worker: Any = served.table(name, context, **inputs)
        except w.CodeFailed as failed:
            worker = failed.said
    finally:
        served.stop()
    sent_by_worker = list(served_shop.requests)
    served_shop.requests.clear()
    try:
        python: Any = _typed(_python(config, queries[method], pb2, inputs), config["tables"][name])
    except Exception as raised:  # noqa: BLE001 -- the Python client's error, compared by its words
        python = _said(raised)
    sent_by_python = list(served_shop.requests)
    served_shop.requests.clear()
    return worker, python, sent_by_worker, sent_by_python


def test_a_unary_method_answers_its_one_row_value_for_value(shop):
    worker, python, sent, expected_sent = _both(shop, "Shop__GetOrder", "GetOrder", id=1)
    _same_rows(worker, python)
    assert sent == expected_sent
    row = worker[0]
    assert row["huge"] == 2**63 - 1  # text in the message's JSON, an integer in its column
    assert row["price"] == 0.1  # a float's shortest digits, as MessageToDict reads it
    assert row["at"] == "2023-11-14T22:13:20.123Z"
    assert row["took"] == "-3.000000500s"
    assert row["mask"] == "aB.cD,x"
    assert row["any"] == {
        "@type": "type.googleapis.com/google.protobuf.Duration",
        "value": "5.000000020s",
    }
    assert row["maybe"] == 0  # proto3 optional: set to its default, still listed
    assert row["wrapped"] == "0"


def test_a_packed_message_of_the_sources_own_type_fails_the_read_as_python_does(shop):
    worker, python, _, _ = _both(shop, "Shop__GetOrder", "GetOrder", id=4)
    expected = (
        "TypeError: Can not find message descriptor by type_url: "
        "type.googleapis.com/provisa.test.grpc_worker.Inner"
    )
    assert python == expected
    assert worker == python


def test_a_message_of_defaults_lists_none_of_them(shop):
    worker, python, _, _ = _both(shop, "Shop__GetOrder", "GetOrder", id=2)
    _same_rows(worker, python)
    assert worker[0]["name"] is None and worker[0]["inner"] is None


def test_unfinite_floats_an_unknown_enum_number_and_the_earliest_timestamp(shop):
    worker, python, _, _ = _both(shop, "Shop__GetOrder", "GetOrder", id=3)
    _same_rows(worker, python)
    assert worker[0]["colour"] == "7" and worker[0]["at"] == "0001-01-01T00:00:00Z"


def test_a_list_method_answers_its_wrapper_as_one_row(shop):
    worker, python, sent, expected_sent = _both(shop, "Shop__ListOrders", "ListOrders")
    _same_rows(worker, python)
    assert sent == expected_sent
    assert len(worker) == 1 and len(worker[0]["orders"]) == 3


def test_a_stream_answers_a_row_for_each_message(shop):
    worker, python, sent, expected_sent = _both(
        shop, "Shop__StreamOrders", "StreamOrders", page_size=5, ids=[1, 3]
    )
    _same_rows(worker, python)
    assert sent == expected_sent
    assert [r["id"] for r in worker] == [3, 1]


def test_a_refusal_fails_the_read_with_its_status_and_words(shop):
    worker, python, _, _ = _both(shop, "Shop__FindMissing", "FindMissing", id=9)
    assert python == "AioRpcError: NOT_FOUND: no such order: ü 100%"
    assert worker == python


def test_a_request_field_the_message_does_not_have_is_left_out(shop):
    worker, python, sent, expected_sent = _both(
        shop, "Shop__GetOrder", "GetOrder", id=1, colour="GREEN", inner={"label": "q", "big": 4}
    )
    _same_rows(worker, python)
    assert sent == expected_sent
    assert sent[0][1].colour == 2 and sent[0][1].inner.big == 4


def test_a_filter_on_a_key_column_reads_the_method_as_python_does(shop):
    """A fetch asks for a page of as many rows as keys, which holds every row only where the key
    is unique: a filtered read calls the table's own method, and the engine filters its rows."""
    worker, python, sent, expected_sent = _both(
        shop,
        "Shop__StreamOrders",
        "StreamOrders",
        {"filters": [{"column": "id", "op": "in", "value": [3, 1]}]},
    )
    _same_rows(worker, python)
    assert sent == expected_sent
    assert [m for m, _ in sent] == ["StreamOrders"]


def test_a_loader_answers_each_key_its_rows_in_one_fetch_as_python_does(shop):
    served_shop, config, queries, pb2, directory = shop
    served = Served(directory, config)
    try:
        found = served.loaded("Shop__GetOrder", {"h1": {"id": 1}, "h3": {"id": 3}, "h9": {"id": 9}})
    finally:
        served.stop()
    ((method, request),) = served_shop.requests
    assert method == "ListOrders" and list(request.ids) == [1, 3, 9] and request.page_size == 3
    fetch = queries["GetOrder"].by_keys["id"]

    async def run() -> list[dict]:
        async with grpc.aio.insecure_channel(config["server_address"]) as channel:
            return await execute_by_keys(channel, pb2, fetch, [1, 3, 9])

    matched = by_keys.rows_by_key([1, 3, 9], asyncio.run(run()), "id")
    table = config["tables"]["Shop__GetOrder"]
    for key, value in (("h1", 1), ("h3", 3), ("h9", 9)):
        _same_rows(found[key], _typed(matched[value], table))
    assert [r["id"] for r in found["h3"]] == [3] and found["h9"] == []


def test_a_limited_stream_is_left_once_it_has_answered_the_limit(shop):
    served_shop, config, _, _, directory = shop
    served = Served(directory, config)
    try:
        rows = served.table("Shop__StreamOrders", {"limit": 2}, page_size=HOLD)
        # Asked while the worker still runs: its stopping would close the call too.
        assert served_shop.left.wait(10), "the service was told its stream was left"
    finally:
        served.stop()
    assert [r["id"] for r in rows] == [1, 2]


def test_a_stream_read_with_a_filter_reads_every_message(shop):
    served_shop, config, _, _, directory = shop
    served = Served(directory, config)
    try:
        context = {"limit": 1, "filters": [{"column": "name", "op": "eq", "value": "three"}]}
        rows = served.table("Shop__StreamOrders", context)
    finally:
        served.stop()
    # The engine applies the filter and the limit; the worker sends every message's row.
    assert [r["id"] for r in rows] == [1, 2, 3]


def test_the_code_declares_the_registrations_tables_and_inputs(shop):
    _, config, queries, _, _ = shop
    manifest = gc.GrpcCode(config).manifest()
    for method, query in queries.items():
        export = manifest.export(f"Shop__{method}")
        assert [p.name for p in export.parameters] == [c.name for c in query.input_fields]
    assert manifest.export("Shop__GetOrder").loader
    assert not manifest.export("Shop__ListOrders").loader
