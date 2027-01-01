# Copyright (c) 2026 Kenneth Stott
# Canary: 3a0e3b6e-9a43-4b8c-92c4-0b1c6f2a77d1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2491, REQ-2267: a gRPC source's built-in code is written from its row as the registration
saves it (its ``host``, its .proto at ``path``, its federation hints and the method overrides its
mapping keeps). Written again from the same row, as another server restores it, it is the same
code, so its recorded content hash holds; a change of override is new code."""

# Requirements: REQ-2491, REQ-2267

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from provisa.codesource import builtin
from provisa.grpc_remote import code_source as gc

pytestmark = pytest.mark.unit

PROTO = """
syntax = "proto3";
package written;
message Order { int64 id = 1; string name = 2; }
message GetOrderRequest { int64 id = 1; }
message ListOrdersRequest { repeated int64 ids = 1; }
message ListOrdersResponse { repeated Order orders = 1; }
service Shop {
  rpc GetOrder (GetOrderRequest) returns (Order);
  rpc ListOrders (ListOrdersRequest) returns (ListOrdersResponse);
}
"""

ROW = {
    "type": "grpc_remote",
    "host": "shop.example:50051",
    "port": 0,
    "database": "",
    "username": "",
    "password_ref": "",
    "path": "shop.proto",
    "federation_hints": {
        "namespace": "shop",
        "tls": "true",
        "import_paths": "",
        "cache_ttl": "300",
    },
}


@pytest.fixture
def proto_on_disk(monkeypatch, tmp_path):
    """The source's .proto as the registration reads it, and protoc's folder under ``tmp_path``."""
    monkeypatch.setattr(gc, "proto_text", lambda path, import_paths: PROTO)
    folders = iter(range(1000))

    def mkdtemp(prefix: str) -> str:
        made = tmp_path / f"{prefix}{next(folders)}"
        made.mkdir()
        return str(made)

    monkeypatch.setattr("provisa.core.org_files.mkdtemp", mkdtemp)
    return tmp_path


def _written(directory: Path, row: dict, mapping: dict) -> dict:
    secrets = asyncio.run(
        builtin._generate(
            directory,
            "shop-src",
            "grpc_remote",
            mapping,
            row["path"],
            None,
            None,
            builtin.reached_of("grpc_remote", row),
        )
    )
    assert secrets == {}
    return json.loads((directory / gc.CONFIG_FILE).read_text())


def test_the_code_is_written_from_the_saved_row(proto_on_disk):
    config = _written(proto_on_disk / "a", ROW, {})
    assert config["server_address"] == "shop.example:50051"
    assert config["tls"] is True
    assert sorted(config["tables"]) == ["shop__Shop__GetOrder", "shop__Shop__ListOrders"]


def test_the_same_row_writes_the_same_code(proto_on_disk):
    mapping = {gc.METHOD_OVERRIDES: {"GetOrder": "query"}}
    first = (proto_on_disk / "a").joinpath(gc.CONFIG_FILE)
    _written(proto_on_disk / "a", ROW, dict(mapping))
    _written(proto_on_disk / "b", ROW, dict(mapping))
    assert first.read_bytes() == (proto_on_disk / "b" / gc.CONFIG_FILE).read_bytes()


def test_a_method_override_is_new_code(proto_on_disk):
    plain = _written(proto_on_disk / "a", ROW, {})
    overridden = _written(
        proto_on_disk / "b", ROW, {gc.METHOD_OVERRIDES: {"ListOrders": "mutation"}}
    )
    assert "shop__Shop__ListOrders" in plain["tables"]
    assert "shop__Shop__ListOrders" not in overridden["tables"]


def test_a_row_without_its_proto_is_refused_by_name(proto_on_disk):
    with pytest.raises(Exception, match="names its path"):
        _written(proto_on_disk / "a", {**ROW, "path": ""}, {})
