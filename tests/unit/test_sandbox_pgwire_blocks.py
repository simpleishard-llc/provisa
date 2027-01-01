# Copyright (c) 2026 Kenneth Stott
# Canary: e311faee-848d-4e88-9f6c-9cd38b0ab772
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sandbox tier's children run their connector servers on ports of their own (REQ-2006): the
supervisor carves the tier's ``PROVISA_SANDBOX_PGWIRE_PORTS`` into a block per child and gives each
child its block as ``PROVISA_PGWIRE_PORTS``; a child's servers -- a code source's sidecar, a
connector's Calcite server -- draw only from it, and one past its end is refused by name."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import os
import socket
import sys
from pathlib import Path

import httpx
import pytest

from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from provisa.federation import pgwire_replica
from provisa.federation.pgwire_replica import PORTS_ENV, PortAllocationError, PortAllocator
from provisa.sandbox_supervisor import CHILD_PGWIRE_PORTS, Supervisor

pytestmark = pytest.mark.unit

#: A child: writes the PROVISA_PGWIRE_PORTS it was given beside it, then answers /live.
_CHILD = """
import os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

port = int(sys.argv[1])
Path(sys.argv[2], str(port)).write_text(os.environ.get("PROVISA_PGWIRE_PORTS", "<none>"))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""

SANDBOX_A, SANDBOX_B = "sbx0123456789ab", "sbxba9876543210"


def _run(count: int) -> range:
    from provisa.core.port_lease import lease_run

    first = lease_run(count)
    return range(first, first + count)


async def _probe(port: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            return (await client.get(f"http://127.0.0.1:{port}/live")).status_code == 200
    except httpx.HTTPError:
        return False


#: How long a test waits for a ready child's answer: the supervisor's ready limit in these tests.
_ANSWER_LIMIT_S = 20.0


async def _live(port: int) -> int:
    """The status a ready child answers ``/live`` with: one request, its error raised. Not
    ``_probe``, whose one second is made for the supervisor's repeated readiness probe and runs
    out while a loaded worker's event loop stalls (run 52768577105). A child that serves one
    connection at a time never answers while a silent one is open, however long this waits."""
    async with httpx.AsyncClient(timeout=_ANSWER_LIMIT_S) as client:
        return (await client.get(f"http://127.0.0.1:{port}/live")).status_code


def _supervisor(
    tmp_path: Path, ports: range, pgwire_ports: range | None
) -> tuple[Supervisor, Path]:
    script = tmp_path / "child.py"
    script.write_text(_CHILD)
    said = tmp_path / "said"
    said.mkdir()
    env = {k: v for k, v in os.environ.items() if k != PORTS_ENV}
    return (
        Supervisor(
            lambda _org, port: [sys.executable, str(script), str(port), str(said)],
            ports,
            _probe,
            admit=lambda _org: None,
            max_children=len(ports),
            telemetry_root=tmp_path / "telemetry",
            pg_connections=len(ports) * child_connections(CHILD_POOL_FLOOR),
            starts_at_once=len(ports),
            ready_timeout_s=_ANSWER_LIMIT_S,
            env=env,
            pgwire_ports=pgwire_ports,
        ),
        said,
    )


def _block(text: str) -> list[int]:
    return [int(p) for p in text.split(",")]


async def test_a_child_answers_while_another_connection_sends_nothing(tmp_path):
    """A probe that gave up after its handshake leaves a connection that sends no request: the
    fake child still answers the next one, as a real child (uvicorn) does."""
    supervisor, _said = _supervisor(tmp_path, _run(1), None)
    try:
        child = await supervisor.ensure(SANDBOX_A)
        with socket.create_connection(("127.0.0.1", child.port)):
            assert await _live(child.port) == 200
    finally:
        await supervisor.stop_all()


async def test_two_children_started_at_once_are_given_disjoint_blocks_of_the_tiers_range(tmp_path):
    ports = _run(2)
    pgwire = range(52000, 52000 + 2 * CHILD_PGWIRE_PORTS)
    supervisor, said = _supervisor(tmp_path, ports, pgwire)
    try:
        a, b = await asyncio.gather(supervisor.ensure(SANDBOX_A), supervisor.ensure(SANDBOX_B))
        block_a = _block((said / str(a.port)).read_text())
        block_b = _block((said / str(b.port)).read_text())
    finally:
        await supervisor.stop_all()
    assert len(block_a) == len(block_b) == CHILD_PGWIRE_PORTS
    assert not set(block_a) & set(block_b)
    assert set(block_a) | set(block_b) <= set(pgwire)
    # A child started again on its port is given the same block.
    assert block_a == list(supervisor.pgwire_block(a.port))


def test_every_child_port_has_a_block_of_its_own():
    ports = range(18200, 18240)
    supervisor = Supervisor(
        lambda _org, _port: [],
        ports,
        _probe,
        admit=lambda _org: None,
        max_children=len(ports),
        telemetry_root=Path("/nonexistent"),
        pg_connections=len(ports) * child_connections(CHILD_POOL_FLOOR),
        starts_at_once=len(ports),
        env={},
        pgwire_ports=range(19000, 19640),
    )
    blocks = [set(supervisor.pgwire_block(port)) for port in ports]
    assert all(len(block) == CHILD_PGWIRE_PORTS for block in blocks)
    assert len(set().union(*blocks)) == len(ports) * CHILD_PGWIRE_PORTS
    assert set().union(*blocks) <= set(range(19000, 19640))


def test_the_range_is_divided_evenly_over_the_child_ports():
    supervisor = Supervisor(
        lambda _org, _port: [],
        range(18200, 18206),
        _probe,
        admit=lambda _org: None,
        max_children=6,
        telemetry_root=Path("/nonexistent"),
        pg_connections=6 * child_connections(CHILD_POOL_FLOOR),
        starts_at_once=6,
        env={},
        pgwire_ports=range(30000, 30050),
    )
    assert supervisor.pgwire_block(18200) == range(30000, 30008)
    assert supervisor.pgwire_block(18205) == range(30040, 30048)


def test_a_range_too_small_for_one_server_per_child_port_is_refused():
    with pytest.raises(ValueError, match="PROVISA_SANDBOX_PGWIRE_PORTS has 79"):
        Supervisor(
            lambda _org, _port: [],
            range(18200, 18240),
            _probe,
            admit=lambda _org: None,
            max_children=40,
            telemetry_root=Path("/nonexistent"),
            pg_connections=40 * child_connections(CHILD_POOL_FLOOR),
            starts_at_once=40,
            env={},
            pgwire_ports=range(19000, 19079),
        )


async def test_a_supervisor_given_no_range_gives_its_children_no_block(tmp_path):
    ports = _run(1)
    supervisor, said = _supervisor(tmp_path, ports, None)
    try:
        child = await supervisor.ensure(SANDBOX_A)
        given = (said / str(child.port)).read_text()
    finally:
        await supervisor.stop_all()
    assert given == "<none>"


_BLOCK = list(range(52100, 52100 + CHILD_PGWIRE_PORTS))


@pytest.fixture
def in_block(monkeypatch):
    """This process is a child given ``_BLOCK``; every port of it free."""
    monkeypatch.setenv(PORTS_ENV, ",".join(str(p) for p in _BLOCK))
    allocator = PortAllocator(is_free=lambda _port: True)
    monkeypatch.setattr(pgwire_replica, "_ENDPOINT_ALLOCATOR", allocator)
    return allocator


def test_a_childs_servers_take_ports_only_inside_its_block(in_block):
    taken: list[int] = []
    for n in range(CHILD_PGWIRE_PORTS // 2):
        pair = in_block.allocate(("org", f"src{n}"))
        taken += [pair.pgwire_port, pair.calcite_child_port]
    assert sorted(taken) == _BLOCK


def test_a_code_sources_sidecar_and_a_connectors_server_share_the_childs_one_block(in_block):
    from provisa.codesource import pgwire_sidecar

    # The sidecar's allocator is the process's: a connector's server allocated first is never
    # handed the same port.
    connector = pgwire_replica.process_ports().allocate(("org", "files-src"))
    sidecar = pgwire_sidecar.process_ports().allocate(("code-sidecar", "org", "code-src"))
    assert pgwire_sidecar.process_ports() is in_block
    used = {connector.pgwire_port, connector.calcite_child_port}
    assert not used & {sidecar.pgwire_port, sidecar.calcite_child_port}
    assert {sidecar.pgwire_port, sidecar.calcite_child_port} <= set(_BLOCK)


def test_a_server_past_the_end_of_the_block_is_refused_by_name(in_block):
    for n in range(CHILD_PGWIRE_PORTS // 2):
        in_block.allocate(("org", f"src{n}"))
    with pytest.raises(PortAllocationError) as refused:
        in_block.allocate(("org", "one-too-many"))
    message = str(refused.value)
    assert "one-too-many" in message
    assert PORTS_ENV in message
    assert f"{_BLOCK[0]}..{_BLOCK[-1]}" in message


def test_a_process_given_no_block_scans_up_from_the_default_bases(monkeypatch):
    monkeypatch.delenv(PORTS_ENV, raising=False)
    pair = PortAllocator(is_free=lambda _port: True).allocate(("org", "src"))
    assert pair.pgwire_port == pgwire_replica.PGWIRE_DEFAULT_PORT
    assert pair.calcite_child_port == pgwire_replica.CALCITE_CHILD_DEFAULT_PORT
