# Copyright (c) 2026 Kenneth Stott
# Canary: a59dbf81-56b2-44dd-8df9-667afc95d390
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: every control-plane PostgreSQL connection sets idle_in_transaction_session_timeout."""

# Requirements: REQ-2006

from __future__ import annotations

import socket

from provisa.core.database import (
    IDLE_TXN_TIMEOUT_MS,
    control_plane_lock_engine,
    create_engine_from_url,
    pg_engine,
)

URL = "postgresql+psycopg://u:p@localhost:5432/db"


def test_timeout_is_sixty_seconds():
    assert IDLE_TXN_TIMEOUT_MS == 60_000


def test_pg_engine_sets_option_in_connect_args():
    engine = pg_engine(URL, use_pgbouncer=False)
    assert "idle_in_transaction_session_timeout=60000" in _connect_args(engine)["options"]


def _connect_args(engine) -> dict:
    cargs = {}
    orig = engine.dialect.connect

    def capture(*a, **kw):
        cargs.update(kw)
        raise RuntimeError("stop")

    engine.dialect.connect = capture
    try:
        engine.raw_connection()
    except Exception:
        pass
    finally:
        engine.dialect.connect = orig
    return cargs


def test_existing_options_are_kept():
    engine = pg_engine(URL, use_pgbouncer=False, connect_args={"options": "-csearch_path=org_x"})
    opts = _connect_args(engine)["options"]
    assert "-csearch_path=org_x" in opts
    assert "idle_in_transaction_session_timeout=60000" in opts


def test_url_options_are_kept_with_the_timeout():
    engine = pg_engine(URL + "?options=-csearch_path%3Dorg_x,public", use_pgbouncer=False)
    cargs = _connect_args(engine)
    assert "-csearch_path=org_x,public" in cargs["options"]
    assert "idle_in_transaction_session_timeout=60000" in cargs["options"]


def test_pgbouncer_store_gets_no_startup_option():
    assert "options" not in _connect_args(pg_engine(URL, use_pgbouncer=True))


def test_a_connection_notices_a_dead_server():
    # REQ-2006: a server suspended while a statement waits for its answer sends no packet to say so.
    for pgbouncer in (False, True):
        cargs = _connect_args(pg_engine(URL, use_pgbouncer=pgbouncer))
        assert cargs["keepalives"] == 1
        assert cargs["tcp_user_timeout"] == 60_000
        idle = cargs["keepalives_idle"] + cargs["keepalives_interval"] * cargs["keepalives_count"]
        assert idle == 60
    # What the operator's URL says itself is left to it.
    cargs = _connect_args(pg_engine(URL + "?keepalives_idle=7", use_pgbouncer=False))
    assert str(cargs["keepalives_idle"]) == "7"


def test_a_lock_session_is_watched_by_the_server_too():
    engine = control_plane_lock_engine(URL)
    opts = _connect_args(engine)["options"]
    assert "tcp_keepalives_idle=30" in opts and "tcp_user_timeout=60000" in opts
    assert "idle_in_transaction_session_timeout=60000" in opts


def test_create_engine_from_url_applies_it():
    engine = create_engine_from_url(URL)
    assert "idle_in_transaction_session_timeout=60000" in _connect_args(engine)["options"]


def test_set_role_session_defaults_alters_the_role_on_the_server_one_at_a_time(monkeypatch):
    # Every environment's layout sets it (init_schema), and a sandbox's environments are laid out
    # at once: two ALTER ROLEs of one role at once fail "tuple concurrently updated" (testdata's
    # open on cloud-dev, 2026-11-30, answered 500). A server advisory lock serializes them.
    from contextlib import contextmanager

    from provisa.core import database

    seen = []

    class Conn:
        def execute(self, stmt):
            seen.append(str(stmt))

    @contextmanager
    def fake_lock_connection(source):
        seen.append(("direct", source))
        yield Conn()

    monkeypatch.setattr(database, "control_plane_lock_connection", fake_lock_connection)
    monkeypatch.setattr(database, "_socket_of", lambda sc: socket.socket())
    database.set_role_session_defaults(URL)
    assert seen == [
        ("direct", URL),
        "SET lock_timeout = 300000",  # REQ-2006: a holder that is stuck is not waited for forever
        f"SELECT pg_advisory_lock({database.ROLE_SETTING_LOCK_KEY})",
        "RESET lock_timeout",
        "ALTER ROLE CURRENT_USER SET idle_in_transaction_session_timeout = 60000",
        # REQ-748: a statement reading the control plane's views on a JIT-on server spent seconds
        # compiling each view's plan (release 517 integration run 48166136101: tag_instances
        # 5.2s with JIT on, 0.007s off), whatever path reached it: a source that shares its
        # database and login, the engine's attach, the admin terminal.
        "ALTER ROLE CURRENT_USER SET jit = off",
        f"SELECT pg_advisory_unlock({database.ROLE_SETTING_LOCK_KEY})",
    ]
