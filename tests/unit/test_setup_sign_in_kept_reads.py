# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3f5b72-1e49-4c06-b7a8-52c90de4f1b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Sign-in turned on by setup on another worker ends the reads this one's compiled listener answers
without Python, on a real server."""

# Requirements: REQ-120, REQ-1900, REQ-2404

from __future__ import annotations

import asyncio
import time
import types
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml

from provisa._encoders.token import BOUND_S
from provisa.api.kept_reads import TEND_S
from provisa.auth import access_watch, sign_in_turned_on
from provisa.core.database import Database, create_engine_from_url
from provisa.core.schema_admin import local_users
from tests.integration.mcp_pin import PRINCIPAL
from tests.integration.worker_boot_harness import kept_reads_settled
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    _TRIPS,
    _ask,
    _kept,
    _signed_in,
    _launched,
    _state,
    _stays_kept,
    _watcher,
    postgres,  # noqa: F401
)

_NEVER = "600"


@pytest.fixture
def server(postgres):  # noqa: F811
    """Its config watcher checks every ten minutes: no request here waits for it."""
    env = {"PROVISA_CONFIG_RELOAD_INTERVAL": _NEVER}
    with _launched(postgres, "provisa_kept_reads_setup", env=env) as boot:
        yield boot


def test_a_kept_read_asks_for_a_sign_in_once_setup_answered(server):
    query, variables = _TRIPS
    # Unsecured, a read is kept past the age of the oldest reading it is served on.
    _stays_kept(server, query, variables, for_s=BOUND_S + 2)
    assert _ask(server, query, variables).status == 200

    # What setup on another worker does: the shared file, the announcement, the wait.
    path = Path(server.data_dir) / "provisa.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), "auth": _AUTH}))
    engine = create_engine_from_url(server.url)

    async def _setup_elsewhere() -> None:
        state = types.SimpleNamespace(admin_db=Database(engine, name="admin"))
        await sign_in_turned_on.announce(state)
        await asyncio.sleep(sign_in_turned_on.KNOWN_WITHIN_S)

    try:
        asyncio.run(_setup_elsewhere())
    finally:
        engine.dispose()

    served = _state(server)["served"]
    assert _ask(server, query, variables).status == 401
    assert _state(server)["served"] == served

    # And this worker signs people in, by the configuration setup wrote.
    who = _signed_in(server, "newcomer", "analyst")
    assert _ask(server, query, variables, **who).status == 200


def test_an_account_written_before_a_server_is_settled_ends_no_read_kept_after(server):
    """The launcher writes one once the server is up (``WorkerBoot._seat``). The server's watcher is
    held still meanwhile, as when that write falls between two of its looks."""
    query, variables = _TRIPS
    assert _ask(server, query, variables, **_PYTHONS).status == 200  # its stamps are watched
    _watcher(server, reads=False)
    engine = create_engine_from_url(server.url)
    try:
        with engine.begin() as conn:
            wrote = conn.execute(
                sa.update(local_users)
                .where(local_users.c.id == PRINCIPAL)
                .values(display_name="written again")
            )
            assert wrote.rowcount == 1
    finally:
        engine.dispose()
    kept_reads_settled(server)
    _kept(server, query, variables)
    _watcher(server, reads=True)

    # Longer than the watcher takes to read, and the look at the kept reads to compare.
    until = time.monotonic() + access_watch.EVERY_S + TEND_S + 1.5
    while time.monotonic() < until:
        served = _state(server)["served"]
        assert _ask(server, query, variables).status == 200
        assert _state(server)["served"] == served + 1
        time.sleep(0.02)
