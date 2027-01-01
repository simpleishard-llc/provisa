# Copyright (c) 2026 Kenneth Stott
# Canary: 46c55ed5-e635-4628-ab06-e1ead2344598
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How every worker turns sign-in on when setup, answered by one of them, does (REQ-120, REQ-1900).

Setup writes the ``auth`` section to the config file the workers of a server share and builds on
it. It then stores a new value in the ``deployment_settings`` row :data:`ROW` and advances the
platform's ``access`` stamp, in one transaction (:func:`announce`). Each worker remembers the value
stored when it last read the file.

A worker about to serve with no sign-in first asks :func:`confirm_off`, which compares the access
stamp in memory (``provisa/auth/access_watch.py``). When the stamp moved it reads the row, and when
that is another value it reads the file again and turns sign-in on. The readings compared are under
``BOUND_S`` old, and a worker that has none and cannot read the stamp now is refused the request
(:class:`access_watch.Unconfirmed`). So :data:`KNOWN_WITHIN_S` after the announcement every worker
has sign-in on or answers nothing, and only then does setup answer.

A worker nobody asks turns it on at its config watcher's next check (:func:`take_up`).

THE FILE AND THE ANNOUNCEMENT AGREE. A worker told of a file that does not say how to sign in
refuses its callers, so setup takes its file back only when the announcement is known not to be
stored. A control plane that cannot say is told again until it has it."""

# Requirements: REQ-120, REQ-539, REQ-1900, REQ-1914, REQ-2404

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
import sqlalchemy.exc as sa_exc
import yaml

from provisa._encoders.token import BOUND_S
from provisa.auth import access_watch
from provisa.core import config_stamp
from provisa.core.schema_admin import deployment_settings as _table

if TYPE_CHECKING:
    from provisa.core.database import Database

log = logging.getLogger(__name__)

#: The ``deployment_settings`` row holding which announcement is the last. It names no provider and
#: holds no key: those are in the config file.
ROW = "auth.sign_in_turned_on"

#: How long after an announcement no worker serves without sign-in any more: the age of the oldest
#: reading a request is served on, and how often the compiled listener's reads are looked at
#: (``kept_reads.TEND_S``, 0.5 s) with as much again to spare.
KNOWN_WITHIN_S = BOUND_S + 1.0


#: How long the look at whether an announcement was stored waits for its transaction to end.
_SETTLES_WITHIN_S = 5.0

#: How long between two tries of an announcement the control plane did not answer.
_AGAIN_S = 1.0


class NotAnswered(Exception):
    """The control plane does not say whether the announcement was stored. It is made again until it
    is, so the config file has to stay."""

    def __str__(self) -> str:
        return (
            "Sign-in is on, and the control plane did not confirm that every server has it. "
            "They are told as soon as it answers."
        )


class SignInNotRead(access_watch.Unconfirmed):
    """Sign-in was turned on, and the config file this worker reads does not say how."""

    def __str__(self) -> str:
        return "sign-in is on, and this server has no configuration for it"


@dataclass
class _Seen:
    """What this worker last knew of the announcements of the control plane ``db``."""

    db: Any
    turn: str | None  # the row's value when the config file was last read
    stamp: int | None = None  # the access stamp ``turn`` was found still stored at


_seen: _Seen | None = None
_taking_up = threading.Lock()


def _stored(db: Database) -> str | None:
    from provisa.core.database import bounded_connection

    with bounded_connection(db.engine) as conn:
        value = conn.execute(sa.select(_table.c.value).where(_table.c.key == ROW)).scalar()
    return None if value is None else json.loads(value)


def about_to_read_config(db: Database) -> str | None:
    """The last announcement, taken before the config file is read: one made since then is another.
    For :func:`config_read`, once the sign-in of that file is bound."""
    return _stored(db)


def config_read(db: Database, turn: str | None) -> None:
    """This worker's sign-in is the config file's as of the announcement ``turn``. Said only once
    it is bound: until then, and after a read or build that failed before, the worker still knows
    no more than it did."""
    global _seen
    with _taking_up:
        _seen = _Seen(db, turn)


def _seen_of(db: Database) -> _Seen:
    """Under the lock."""
    global _seen
    if _seen is None or _seen.db is not db:
        _seen = _Seen(db, None)
    return _seen


async def announce(state: Any) -> None:
    """Tell every other worker that the config file turns sign-in on. This one has it on.

    Returns once that is stored, also when only the answer to its commit was lost. A failure says
    that nothing was stored, :class:`NotAnswered` excepted. The caller runs it to its end
    (``request_deadline.to_its_end``): one cut short would not learn which it was."""
    db: Database | None = state.admin_db
    assert db is not None, "the platform plane is up before setup is served"
    turn = uuid.uuid4().hex
    try:
        await _store(db, turn)
    except BaseException as exc:
        if not _was_stored(db, turn):
            raise
        log.warning("sign-in was announced, though its commit was not answered: %s", exc)
    _told(db, turn)


async def _store(db: Database, turn: str) -> None:
    async with db.acquire() as conn, conn.transaction():
        await conn.execute_core(sa.delete(_table).where(_table.c.key == ROW))
        await conn.execute_core(
            sa.insert(_table).values(key=ROW, value=json.dumps(turn), updated_by="setup")
        )
        await config_stamp.advance(conn, config_stamp.ACCESS)


def _told(db: Database, turn: str) -> None:
    with _taking_up:
        _seen_of(db).turn = turn


def _was_stored(db: Database, turn: str) -> bool:
    """Whether the announcement ``turn``, whose transaction failed here, is stored."""
    try:
        return _settled(db) == turn
    except Exception as exc:  # allow-ble: whatever kept it from being read, it may be stored
        log.warning("sign-in is on, and the control plane cannot be told yet: %s", exc)
        _announce_until_stored(db, turn)
        raise NotAnswered from exc


def _settled(db: Database) -> str | None:
    """The last announcement, once no transaction making one is open. A server whose client's
    connection dropped may still be committing: it holds the access stamp's row until it has."""
    from provisa.core.database import bounded_connection
    from provisa.core.schema_org import config_stamp as stamps

    wait_ms = str(int(_SETTLES_WITHIN_S * 1000))
    with bounded_connection(db.engine, begin=True) as conn:
        conn.execute(sa.select(sa.func.set_config("lock_timeout", wait_ms, True)))
        conn.execute(
            sa.select(stamps.c.stamp).where(stamps.c.kind == config_stamp.ACCESS).with_for_update()
        ).one()
        value = conn.execute(sa.select(_table.c.value).where(_table.c.key == ROW)).scalar()
    return None if value is None else json.loads(value)


def _announce_until_stored(db: Database, turn: str) -> None:
    from provisa.core.connection_loop import BackgroundShuttingDown, spawn_long_lived

    async def _again() -> None:
        while True:
            await asyncio.sleep(_AGAIN_S)
            try:
                await _store(db, turn)
            except Exception as exc:  # allow-ble: a background loop's boundary -- tried again
                log.debug("sign-in could not be announced: %s", exc)
                continue
            _told(db, turn)
            log.warning("sign-in is announced: the control plane answers again")
            return

    try:
        spawn_long_lived(_again(), name="sign-in-announcement")
    except BackgroundShuttingDown:
        log.error("this server is stopping before sign-in was announced: restart the others too")


def _planes(state: Any) -> Any:
    from provisa.auth.held_assignments import root_org_id

    home = root_org_id(state)
    return access_watch.of(state).planes(home, home)


def confirm_off(state: Any) -> None:
    """Called before serving with no sign-in: returns once ``state`` holds what the deployment's
    sign-in is, which the caller reads again. :class:`access_watch.Unconfirmed` when this worker
    cannot say. In memory while nothing has changed."""
    if state.admin_db is None:
        return  # no control plane is bound: no other worker shares one
    stamp = access_watch.of(state).reading(_planes(state)).platform
    seen = _seen
    if seen is not None and seen.db is state.admin_db and seen.stamp == stamp:
        return
    take_up(state)
    with _taking_up:
        _seen_of(state.admin_db).stamp = stamp


def still_off(state: Any) -> bool:
    """:func:`confirm_off` from memory alone, for what the compiled listener answers unasked."""
    held = access_watch.of(state).stamps.current(_planes(state))
    seen = _seen
    return (
        held is not None
        and seen is not None
        and seen.db is state.admin_db
        and seen.stamp == held.platform
    )


def take_up(state: Any) -> None:
    """Turn sign-in on here when it was announced since this worker read its config file."""
    from provisa.auth.wiring import auth_setting, bind_deployment_auth
    from provisa.core.config_loader import read_config_with_includes
    from provisa.core.config_location import config_path
    from provisa.core.database import PoolBusy

    with _taking_up:
        seen = _seen_of(state.admin_db)
        try:
            turn = _stored(state.admin_db)
        except (sa_exc.SQLAlchemyError, PoolBusy) as exc:
            raise access_watch.Unconfirmed from exc
        if turn == seen.turn:
            return
        try:
            raw = read_config_with_includes(config_path())
            auth = raw.get("auth")
            if not auth or auth_setting(auth, "provider") == "none":
                raise ValueError("the config file names no sign-in provider")
            bind_deployment_auth(state, raw)
        except (OSError, KeyError, ValueError, yaml.YAMLError) as exc:
            # Every surface refuses a sign-in that is on and has no configuration. A KeyError is a
            # variable the file names and this server does not have.
            state.auth_middleware_active = True
            raise SignInNotRead from exc
        seen.turn = turn
    log.warning("sign-in is on: it was turned on through another worker")
