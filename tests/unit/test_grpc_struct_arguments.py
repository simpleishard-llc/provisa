# Copyright (c) 2026 Kenneth Stott
# Canary: 2c91b7d4-0f3e-4a68-8d15-6be0a47f93c2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit: a native gRPC request's ``where`` and ``field_args``, each a ``google.protobuf.Struct``,
are read as the HTTP gRPC proxy's JSON objects are (REQ-1929)."""

# Requirements: REQ-1929

from __future__ import annotations

from typing import Any

import pytest
from google.protobuf.json_format import ParseDict
from google.protobuf.struct_pb2 import Struct

from provisa.grpc.query_ir import FilterError, grpc_table_to_graphql
from tests.grpc_model import grpc_model

_COLUMNS = [("order_id", "integer"), ("amount", "double precision"), ("region", "varchar")]


def _lowered(where: Any = None, field_args: Any = None) -> Any:
    schema, ctx = grpc_model(_COLUMNS)
    return grpc_table_to_graphql(ctx, schema, "Orders", 10, where_msg=where, field_args=field_args)


@pytest.mark.parametrize(
    "where",
    [
        {"region": {"eq": "east"}},
        {"order_id": {"gte": 3}},
        {"amount": {"lt": 2.5}},
        {"region": {"is_null": False}},
        {"_or": [{"order_id": {"in": [1, 2]}}, {"_not": {"region": {"eq": "east"}}}]},
    ],
)
def test_a_struct_condition_is_the_objects(where):
    text, variables = _lowered(where=ParseDict(where, Struct()))
    assert (text, variables) == _lowered(where=where)
    assert repr(variables) == repr(_lowered(where=where)[1])  # 3, not 3.0
    assert variables["where"]


@pytest.mark.parametrize(
    "args",
    [
        {"": {"distinct_on": ["region"]}},
        {"": {"where": {"order_id": {"gt": 3}}}},
    ],
)
def test_struct_field_arguments_are_the_objects(args):
    lowered = _lowered(field_args=ParseDict(args, Struct()))
    assert lowered == _lowered(field_args=args)
    assert lowered != _lowered()


def test_a_struct_condition_names_the_unreadable_field():
    with pytest.raises(FilterError, match="secret"):
        _lowered(where=ParseDict({"secret": {"eq": 1}}, Struct()))
