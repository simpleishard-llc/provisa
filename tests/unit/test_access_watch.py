# Copyright (c) 2026 Kenneth Stott
# Canary: 606851a6-6bbe-4939-8d78-e3f8e2dd2683
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How a worker confirms its callers' access from memory (provisa/auth/access_watch.py, REQ-2404).

The bound itself, with time injected, is held in rust/ops/token/src/watch.rs; here, the readings
against a control plane: served from memory within the bound, read by the request once they lapse,
and refused when they can be neither."""

# Requirements: REQ-2404

from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from provisa._encoders.token import BOUND_S, Moment
from provisa.auth import access_watch
from provisa.auth.access_watch import AccessWatch, Unconfirmed
from provisa.core.environments import PROD

ORG = "default"


@pytest.fixture
def state(control_plane):
    return SimpleNamespace(
        admin_db=control_plane.platform,
        platform_model_db=SimpleNamespace(engine=control_plane.engine()),
    )


@pytest.fixture
def grant(control_plane):
    """Write a role grant, as any other worker does."""
    engine = control_plane.engine()

    def _write(user_id: str) -> None:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    f"INSERT INTO org_{ORG}.user_role_assignments (user_id, role_id, domain_id) "
                    "SELECT :user, id, '*' FROM "
                    f"org_{ORG}.roles ORDER BY id LIMIT 1"
                ),
                {"user": user_id},
            )

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"INSERT INTO org_{ORG}.roles (id, capabilities, domain_access) "
                "VALUES ('analyst', '[]', '[]') ON CONFLICT DO NOTHING"
            )
        )
    return _write


def _unreachable(monkeypatch) -> None:
    def _refused(engine, **_):  # noqa: ARG001  # bounded_connection's
        raise sa.exc.OperationalError("connect", None, Exception("connection refused"))

    monkeypatch.setattr(access_watch.database, "bounded_connection", _refused)


def test_a_reading_within_the_bound_asks_no_database(state, monkeypatch):
    watch = AccessWatch(state)
    planes = watch.planes(ORG, ORG, PROD)
    read = watch.reading(planes)
    _unreachable(monkeypatch)
    again = watch.reading(planes)
    assert (again.platform, again.home, again.org) == (read.platform, read.home, read.org)


def test_the_watcher_brings_a_write_within_the_bound(state, grant, monkeypatch):
    """Whatever ``config.reload_interval`` is: an hour here."""
    monkeypatch.setenv("PROVISA_CONFIG_RELOAD_INTERVAL", "3600")
    from provisa.core.connection_loop import shutdown_background

    access_watch.start(state)
    try:
        watch = access_watch.of(state)
        planes = watch.planes(ORG, ORG, PROD)
        before = watch.reading(planes).org
        # From here on the watcher alone reads.
        _unreachable(monkeypatch)
        grant("ada")
        saved = time.monotonic()
        while watch.reading(planes).org == before:
            assert time.monotonic() - saved < BOUND_S
            time.sleep(0.05)
    finally:
        shutdown_background()


def test_with_the_watcher_stalled_the_request_reads_for_itself(state, grant):
    watch = AccessWatch(state)  # nothing runs it
    planes = watch.planes(ORG, ORG, PROD)
    before = watch.reading(planes).org
    grant("ada")
    assert watch.reading(planes).org == before  # within the bound
    _lapse(watch)
    assert watch.reading(planes).org > before


def _lapse(watch: AccessWatch) -> None:
    """What is held was read the whole bound ago."""
    held = watch.stamps
    aged = access_watch.Watch()
    for planes in watch._planes.values():
        read = held.current(planes)
        assert read is not None
        assert aged.current(planes) is None  # asked about, as before
        for schema, stamp in zip(planes.schemas, (read.platform, read.home, read.org)):
            aged.saw(schema, stamp, read.at, Moment(ago=BOUND_S))
    watch.stamps = aged


def test_a_worker_that_cannot_read_refuses_once_the_bound_has_passed(state, monkeypatch):
    watch = AccessWatch(state)
    planes = watch.planes(ORG, ORG, PROD)
    watch.reading(planes)
    _unreachable(monkeypatch)
    watch.reading(planes)
    _lapse(watch)
    with pytest.raises(Unconfirmed):
        watch.reading(planes)


def test_an_org_that_is_gone_is_let_go_and_the_others_are_read(state, control_plane):
    with control_plane.engine().begin() as conn:
        conn.execute(sa.text("CREATE SCHEMA org_gone"))
        conn.execute(
            sa.text(f"CREATE TABLE org_gone.config_stamp AS SELECT * FROM org_{ORG}.config_stamp")
        )
    watch = AccessWatch(state)
    gone, home = watch.planes(ORG, "gone", PROD), watch.planes(ORG, ORG, PROD)
    watch.reading(gone)
    with control_plane.engine().begin() as conn:
        conn.execute(sa.text("DROP SCHEMA org_gone CASCADE"))
    conns: dict = {}
    try:
        watch._tick(conns)
        assert not watch._failing
    finally:
        access_watch._close(conns)
    assert set(watch.stamps.watched()) == set(home.schemas)
    watch.reading(home)
    with pytest.raises(Unconfirmed):
        watch.reading(gone)


def test_a_watcher_that_cannot_read_says_so_once_and_goes_on(state, monkeypatch, caplog):
    watch = AccessWatch(state)
    watch.reading(watch.planes(ORG, ORG, PROD))
    read, conns = watch._read, {}

    def _lost(conn, schemas):  # noqa: ARG001  # _read's
        raise sa.exc.OperationalError("read", None, Exception("connection lost"))

    with caplog.at_level(logging.WARNING, logger=access_watch.__name__):
        monkeypatch.setattr(watch, "_read", _lost)
        watch._tick(conns)
        watch._tick(conns)
        assert conns == {}
        monkeypatch.setattr(watch, "_read", read)
        try:
            watch._tick(conns)
        finally:
            access_watch._close(conns)
    said = [r.getMessage() for r in caplog.records]
    assert [("not being read" in m, "read again" in m) for m in said] == [
        (True, False),
        (False, True),
    ]
