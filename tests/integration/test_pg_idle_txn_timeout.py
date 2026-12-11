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
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa

from provisa.core.database import create_engine_from_url, pg_engine, set_role_session_defaults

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


def _plain_session_setting(pg) -> str:
    """A session opened with NO client startup option, as PgBouncer opens its server connections."""
    engine = sa.create_engine(_url(pg), poolclass=sa.pool.NullPool)
    try:
        with engine.connect() as conn:
            return conn.execute(sa.text("SHOW idle_in_transaction_session_timeout")).scalar()
    finally:
        engine.dispose()


def test_server_side_default_binds_a_session_without_client_options(docker_postgres):
    # REQ-2006: a store behind PgBouncer gets the timeout from the role, not from `options`.
    set_role_session_defaults(_url(docker_postgres))
    assert _plain_session_setting(docker_postgres) == "1min"


def test_server_side_default_turns_jit_off_for_a_session_without_client_options(docker_postgres):
    # REQ-748: the control plane's views are not JIT compiled on any session its role opens (a
    # colocated source's connection, the engine's attach), as the admin terminal's are not.
    set_role_session_defaults(_url(docker_postgres))
    engine = sa.create_engine(_url(docker_postgres), poolclass=sa.pool.NullPool)
    try:
        with engine.connect() as conn:
            assert conn.execute(sa.text("SHOW jit")).scalar() == "off"
    finally:
        engine.dispose()


def test_pgbouncer_flagged_store_session_reports_one_minute(docker_postgres):
    # The server itself stands in for PgBouncer: the engine sends no startup option.
    direct = f"{docker_postgres['host']}:{docker_postgres['port']}"
    engine = create_engine_from_url(_url(docker_postgres) + f"?use_pgbouncer=true&direct={direct}")
    try:
        set_role_session_defaults(engine)
        engine.dispose()  # pooled connections opened before the role setting do not carry it
        with engine.connect() as conn:
            assert (
                conn.execute(sa.text("SHOW idle_in_transaction_session_timeout")).scalar() == "1min"
            )
    finally:
        engine.dispose()


def test_concurrent_role_settings_all_succeed(docker_postgres):
    # A sandbox's environments are laid out at once, each setting the role's default: unserialized,
    # two ALTER ROLEs of one role fail "tuple concurrently updated" (testdata on cloud-dev,
    # 2026-11-30).
    url = _url(docker_postgres)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for done in [pool.submit(set_role_session_defaults, url) for _ in range(32)]:
            done.result()
    assert _plain_session_setting(docker_postgres) == "1min"
