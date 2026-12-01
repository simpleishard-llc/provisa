# Copyright (c) 2026 Kenneth Stott
# Canary: e4a91c63-2d7f-4b58-9c0e-3f6b8a1d5e92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo bundle build's ports (scripts/demo_bundle.py, REQ-2049): each server and store of the
build is given a port no other process can take before it binds. A port found by binding port 0
and closing it is in the kernel's ephemeral range, where the build server's own outbound
connections during its startup took it (walk run 46524079040: ``[Errno 98] ... address already in
use`` at the seeding server's bind)."""

# Requirements: REQ-2049

from __future__ import annotations

import importlib.util
from pathlib import Path

from provisa.core.port_lease import os_ephemeral_range

_REPO = Path(__file__).resolve().parents[2]


def _builder():
    spec = importlib.util.spec_from_file_location(
        "demo_bundle_ports", _REPO / "scripts" / "demo_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_build_port_is_outside_the_ephemeral_range_and_never_given_twice():
    builder = _builder()
    first, last = os_ephemeral_range()
    ports = [builder._free_port() for _ in range(20)]
    assert [p for p in ports if first <= p <= last] == []
    assert len(set(ports)) == len(ports)
    protocols = builder._protocol_ports()
    assert not set(int(p) for p in protocols.values()) & set(ports)
