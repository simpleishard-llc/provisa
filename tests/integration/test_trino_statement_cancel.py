# Copyright (c) 2026 Kenneth Stott
# Canary: 77198fba-e83c-4764-a820-1a8dda171b45
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request that ends early leaves no statement running on Trino (REQ-2282, REQ-1905): read by the
engine's own session over the DB-API, and by a Trino source's driver. Trino's own list of queries
says each was cancelled."""

# Requirements: REQ-1905, REQ-2282

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from provisa.core import request_deadline
from provisa.core.connection_loop import connection_loop
from tests.bound_statements import authored

pytestmark = [pytest.mark.integration, pytest.mark.requires_trino]

_EACH = "UNNEST(sequence(1, 10000))"


def _long(name: str) -> str:
    """A statement that runs for minutes and reads nothing."""
    return (
        f"SELECT count(*) AS {name} FROM {_EACH} AS a(x) CROSS JOIN {_EACH} AS b(y) "
        f"CROSS JOIN {_EACH} AS c(z) CROSS JOIN {_EACH} AS d(w) WHERE x + y + z + w > 7"
    )


def _address() -> dict:
    return {
        "host": os.environ.get("TRINO_HOST", "localhost"),
        "port": int(os.environ["TRINO_PORT"]),
        "user": "itest",
    }


def _ended_as(name: str) -> tuple[str, str]:
    """How Trino says the statement naming ``name`` ended: its state, and the error's name."""
    import trino.dbapi

    with trino.dbapi.connect(**_address()) as conn:
        cur = conn.cursor()
        ends = time.monotonic() + 15
        while True:
            cur.execute(
                "SELECT state, error_code FROM system.runtime.queries "
                f"WHERE query LIKE '%AS {name} FROM%' AND query NOT LIKE '%runtime.queries%'"
            )
            [(state, error)] = cur.fetchall()
            if state in ("FAILED", "FINISHED") or time.monotonic() > ends:
                return state, error
            time.sleep(0.2)


def test_an_engine_session_statement_is_cancelled():
    from provisa.federation.backend import TrinoBackend

    backend = TrinoBackend.__new__(TrinoBackend)
    state = SimpleNamespace(engine_conn_kwargs=_address())
    with pytest.raises(TimeoutError), backend.isolated_sync(state) as session:
        with request_deadline.within(4):
            session.execute(_long("held_session")).fetchall()
    assert _ended_as("held_session") == ("FAILED", "USER_CANCELED")


@pytest.mark.parametrize("read", ["execute", "open_stream"])
def test_a_trino_source_statement_is_cancelled(read):
    from provisa.executor.drivers.sqlalchemy_driver import SQLAlchemyDriver

    name = f"held_{read}"
    driver = SQLAlchemyDriver("trino")
    statement = authored(_long(name), "trino", driver.bind_style)

    async def run() -> None:
        at = _address()
        await driver.connect(at["host"], at["port"], "system", at["user"], "")
        stream = await getattr(driver, read)(statement)
        await stream.fetch(1)

    with connection_loop() as loop, pytest.raises(TimeoutError):
        loop.run(run(), timeout=4)
    assert _ended_as(name) == ("FAILED", "USER_CANCELED")
