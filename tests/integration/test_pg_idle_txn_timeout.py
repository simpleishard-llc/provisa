# Copyright (c) 2026 Kenneth Stott
# Canary: b0901dfd-ce8f-4b27-b838-b436cccf4577
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: a control-plane pool connection carries a 60 second idle-in-transaction timeout, and
the server ends a session left idle in a transaction past it."""

# Requirements: REQ-2006

from __future__ import annotations

import os
import time

import pytest
import sqlalchemy as sa

from provisa.core.database import create_engine_from_url, pg_engine

pytestmark = [pytest.mark.integration]


def _url(pg) -> str:
    return (
        f"postgresql+psycopg://provisa:{os.environ.get('PG_PASSWORD', 'provisa')}"
        f"@{pg['host']}:{pg['port']}/provisa"
    )


def test_pool_connection_shows_one_minute(docker_postgres):
    engine = create_engine_from_url(_url(docker_postgres), pool_size=1)
    try:
        with engine.connect() as conn:
            shown = conn.execute(sa.text("SHOW idle_in_transaction_session_timeout")).scalar()
        assert shown == "1min"
    finally:
        engine.dispose()


def test_session_idle_in_transaction_is_terminated(docker_postgres):
    # A short override, passed through the same connect_args path, stands for the 60 seconds.
    engine = pg_engine(
        _url(docker_postgres),
        use_pgbouncer=False,
        connect_args={"options": "-c idle_in_transaction_session_timeout=1500"},
        pool_size=1,
    )
    try:
        conn = engine.connect()
        conn.execute(sa.text("SELECT 1"))  # opens a transaction, then the session sits idle
        time.sleep(3)
        with pytest.raises(sa.exc.DBAPIError):
            conn.execute(sa.text("SELECT 1"))
        conn.close()
    finally:
        engine.dispose()
