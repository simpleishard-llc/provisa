# Copyright (c) 2026 Kenneth Stott
# Canary: 7b0c52e6-5f1d-4c39-9a86-d27e4f18b0a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An organisation's compiled service keeps the class of every message it reads (REQ-1266,
REQ-1929).

protobuf holds a message class only weakly. One let go is a reference cycle, and a collection takes
it apart; a request handed the class during that collection reads a message with no descriptor,
which ends the server process with a segmentation fault."""

# Requirements: REQ-1266, REQ-1929

from __future__ import annotations

import gc
import subprocess
import sys
import weakref
from pathlib import Path

import pytest
from google.protobuf import message_factory

from provisa.grpc.descriptor import OrgDescriptor

pytestmark = pytest.mark.unit

_PROTO = """syntax = "proto3";
package provisa.v1;
import "google/protobuf/field_mask.proto";
import "google/protobuf/struct.proto";
message Orders { int32 id = 1; }
message OrdersFilter { optional string region = 1; }
message OrdersRequest {
  OrdersFilter filter = 1;
  google.protobuf.Struct where = 2;
  google.protobuf.FieldMask read_mask = 3;
}
service ProvisaService { rpc QueryOrders (OrdersRequest) returns (stream Orders); }
"""

_MESSAGES = [
    "provisa.v1.Orders",
    "provisa.v1.OrdersFilter",
    "provisa.v1.OrdersRequest",
    "google.protobuf.FieldMask",
    "google.protobuf.Struct",
    "google.protobuf.Struct.FieldsEntry",
    "google.protobuf.Value",
    "google.protobuf.ListValue",
]


def _class(service: OrgDescriptor, name: str) -> type:
    return message_factory.GetMessageClass(service.pool.FindMessageTypeByName(name))


@pytest.mark.parametrize("name", _MESSAGES)
def test_a_class_outlives_its_last_message(name: str) -> None:
    service = OrgDescriptor(_PROTO)
    kept = weakref.ref(_class(service, name))
    gc.collect()
    assert kept() is not None


@pytest.mark.parametrize("name", _MESSAGES)
def test_a_request_keeps_the_classes_of_a_service_since_replaced(name: str) -> None:
    """A model change replaces the service while requests decoded with the old one are running."""
    service = OrgDescriptor(_PROTO)
    kept = weakref.ref(_class(service, name))
    request = service.request_class(service.method("QueryOrders"))()
    del service
    gc.collect()
    assert kept() is not None
    del request
    gc.collect()
    assert kept() is None  # and no longer than that


# One thread, so the order is fixed. A code object is not itself collected: it is freed by the
# collection taking apart the cycle that holds it, and its weakref's callback runs there and then,
# as another thread does when something being freed lets go of the interpreter lock. The cycle is
# older than the classes, so it is taken apart before them.
_READ_DURING_A_COLLECTION = """
import faulthandler, gc, sys, weakref
faulthandler.enable()
from google.protobuf import json_format
from provisa.core import org_files
from provisa.grpc.descriptor import OrgDescriptor

proto, read, org_files.org_tmp = sys.argv[1], sys.argv[2], lambda org_id=None: None
part = {
    "request": lambda request: request,
    "where": lambda request: request.where,
    "filter": lambda request: request.filter,
    "read_mask": lambda request: request.read_mask,
}[read]
answer = {
    "request": lambda request: request.HasField("where"),
    "where": json_format.MessageToDict,
    "filter": lambda given: [f.name for f in given.DESCRIPTOR.fields if given.HasField(f.name)],
    "read_mask": lambda mask: [f.name for f in mask.DESCRIPTOR.fields] and list(mask.paths),
}[read]
expected = {
    "request": True, "where": {"id": {"eq": 1.0}}, "filter": ["region"], "read_mask": ["id"]
}[read]

service = OrgDescriptor(proto)
request_class = lambda: service.request_class(service.method("QueryOrders"))
decode = lambda: request_class().FromString(raw)
request = request_class()()
request.where.update({"id": {"eq": 1}})
request.filter.region = "east"
request.read_mask.paths.append("id")
raw = request.SerializeToString()
del request
gc.collect()
gc.disable()

held = []
def meanwhile(_):
    request = decode()
    held.append((request, part(request)))

code = compile("1", "x", "eval")
watched = weakref.ref(code, meanwhile)
cycle = [code]
cycle.append(cycle)
del code, cycle
answer(part(decode()))
gc.collect()
assert len(held) == 1, held
assert answer(held[0][1]) == expected
print("answered")
"""


@pytest.mark.parametrize("read", ["request", "where", "filter", "read_mask"])
def test_a_request_decoded_during_a_collection_is_read(read: str) -> None:
    """In a process of its own: without the classes kept, it ends with a segmentation fault."""
    ran = subprocess.run(
        [sys.executable, "-c", _READ_DURING_A_COLLECTION, _PROTO, read],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (ran.returncode, ran.stdout) == (0, "answered\n"), ran.stderr
