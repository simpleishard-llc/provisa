# Copyright (c) 2026 Kenneth Stott
# Canary: d537ab96-ee12-492c-8eb7-d6a4f7c8639d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The control plane's access stamps, as this worker last read them (REQ-2404).

Every write to a grant, a membership, an account or an access token advances an ``access`` stamp in
its own transaction (``provisa/core/config_stamp.py``). Each worker's watcher reads the stamps its
requests rest on every :data:`EVERY_S` seconds, and a request compares them in memory: the compiled
adapter with what it kept for a credential (``provisa/auth/kept_principals.py``), a pgwire or Bolt
connection with what it signed in under (``provisa/auth/standing.py``).

THE BOUND. A reading serves requests for less than :data:`BOUND_S` seconds from the instant its read
STARTED (``rust/ops/token/src/watch.rs``). A write it did not see was saved after that instant, so a
change holds for every new request within :data:`BOUND_S` seconds of its save. That rests on no
watcher running, no message arriving and no setting: where the watcher has stopped, or cannot reach
the control plane, the readings lapse, the request reads the stamps itself (:meth:`AccessWatch.reading`),
and one that cannot is refused (:class:`Unconfirmed`).

The interval is fixed. ``config.reload_interval`` is how soon a changed MODEL is loaded and an
operator may set it to minutes; it says nothing about access."""

# Requirements: REQ-2404, REQ-1263, REQ-2266

from __future__ import annotations

import asyncio
import logging
import threading
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
import sqlalchemy.exc as sa_exc

from provisa._encoders.token import BOUND_S, Moment, Planes, Reading, Watch
from provisa.core import config_stamp, database
from provisa.core.environments import PROD, org_schema

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.engine import Engine

log = logging.getLogger(__name__)

#: How often the watcher reads. Several reads fit in the bound, so one that fails or is slow does
#: not send a request to the control plane.
EVERY_S = 1.0
assert EVERY_S * 4 <= BOUND_S

#: The SQLSTATE of a read of a schema that is gone.
_UNDEFINED_TABLE = "42P01"


class Unconfirmed(Exception):
    """This worker cannot say whether its callers' access still stands: it has not read the stamps
    within the bound and cannot read them now."""

    def __init__(self) -> None:
        super().__init__("access could not be confirmed with the control plane; try again")


def same_database(one: Engine, other: Engine) -> bool:
    """Whether the two engines connect to one database."""

    def named(engine: Engine) -> tuple[Any, int, str | None]:
        url = engine.url
        return url.host or url.query.get("host"), url.port or 5432, url.database

    return named(one) == named(other)


def _stamp_table(schema: str) -> sa.TableClause:
    return sa.table("config_stamp", sa.column("kind"), sa.column("stamp"), schema=schema)


def _stamps_of(schemas: list[str]) -> sa.CompoundSelect:
    """Each schema's access stamp, by its place in ``schemas``, and the control plane's clock."""
    at = sa.cast(sa.func.floor(sa.func.extract("epoch", sa.func.now())), sa.BigInteger)
    tables = [_stamp_table(schema) for schema in schemas]
    return sa.union_all(
        *(
            sa.select(sa.literal_column(str(place)), table.c.stamp, at).where(
                table.c.kind == config_stamp.ACCESS
            )
            for place, table in enumerate(tables)
        )
    )


def _standing(conn: sa.Connection, schemas: list[str]) -> list[str]:
    """Those of ``schemas`` the control plane still holds."""
    name = conn.dialect.identifier_preparer.format_table
    held = sa.select(
        *(
            sa.func.to_regclass(name(_stamp_table(schema))).is_not(None).label(f"s{place}")
            for place, schema in enumerate(schemas)
        )
    )
    return [s for s, there in zip(schemas, conn.execute(held).one(), strict=True) if there]


class AccessWatch:
    """One worker's readings of the access stamps."""

    def __init__(self, state: Any) -> None:
        self._platform: Engine = state.admin_db.engine
        self._tenant: Engine = state.platform_model_db.engine
        if same_database(self._platform, self._tenant):
            self._tenant = self._platform
        schema = state.admin_db.search_path
        if schema is None:  # the platform plane is the login's own schema
            with database.bounded_connection(self._platform) as conn:
                schema = conn.execute(sa.select(sa.func.current_schema())).scalar_one()
        self._platform_schema: str = schema
        self.stamps = Watch()
        self._planes: dict[tuple[str, str], Planes] = {}
        self._failing = False

    @property
    def one_database(self) -> bool:
        """Whether one statement can read every stamp: the platform and tenant planes are one
        database."""
        return self._tenant is self._platform

    def planes(self, home_org: str, org_id: str) -> Planes:
        """The schemas what a caller may do in ``org_id`` rests on: the platform plane's, the
        deployment's own org's (``home_org``), and the org's."""
        planes = self._planes.get((home_org, org_id))
        if planes is None:
            planes = self._planes[(home_org, org_id)] = Planes(
                platform=self._platform_schema,
                home=org_schema(home_org, PROD),
                org=org_schema(org_id, PROD),
            )
        return planes

    def env_planes(self, org_id: str, env: str) -> Planes:
        """The schemas what a caller served ``env`` of ``org_id``, an environment other than prod,
        rests on besides :meth:`planes`: in the ``org`` place, the environment's own schema, where
        its members' assignments are held and a grant there advances the access stamp (REQ-1602).
        The ``home`` place is the org's production schema, already among :meth:`planes`."""
        if env == PROD:
            raise ValueError(f"prod of org {org_id!r} is among its planes, not an environment's")
        return Planes(
            platform=self._platform_schema,
            home=org_schema(org_id, PROD),
            org=org_schema(org_id, env),
        )

    def reading(self, planes: Planes) -> Reading:
        """The stamps of ``planes``, read within the bound: from memory, else by this request.
        :class:`Unconfirmed` when they can be neither."""
        held = self.stamps.current(planes)
        if held is not None:
            return held
        try:
            for engine, schemas in self._by_database(planes.schemas):
                with database.bounded_connection(engine) as conn:
                    self._read(conn, schemas)
        except (sa_exc.SQLAlchemyError, database.PoolBusy) as exc:
            raise Unconfirmed from exc
        held = self.stamps.current(planes)
        if held is None:  # a plane is gone, or its read took longer than the bound
            raise Unconfirmed
        return held

    def _by_database(self, schemas: Iterable[str]) -> Iterable[tuple[Engine, list[str]]]:
        """``schemas``, each once, by the database that holds them."""
        held: dict[Engine, list[str]] = {}
        for schema in dict.fromkeys(schemas):
            engine = self._platform if schema == self._platform_schema else self._tenant
            held.setdefault(engine, []).append(schema)
        return held.items()

    def _read(self, conn: sa.Connection, schemas: list[str]) -> None:
        """Read the stamps of ``schemas`` on ``conn`` and record them. A schema that is gone (its
        org was deleted, by this process or another) is let go, and the others are read."""
        while schemas:
            began = Moment()
            try:
                rows = conn.execute(_stamps_of(schemas)).all()
            except sa_exc.ProgrammingError as exc:
                if getattr(exc.orig, "sqlstate", None) != _UNDEFINED_TABLE:
                    raise
                conn.rollback()
                there = _standing(conn, schemas)
                if there == schemas:
                    raise
                for schema in set(schemas) - set(there):
                    self.stamps.forget(schema)
                schemas = there
                continue
            for place, stamp, at in rows:
                self.stamps.saw(schemas[place], stamp, at, began)
            return

    # ── the watcher ──────────────────────────────────────────────────────────────────────────

    async def run(self) -> None:
        """Read what is watched, every :data:`EVERY_S` seconds, on this coroutine's own thread and
        on connections of its own: no request waits for it and it waits for no request."""
        conns: dict[Engine, sa.Connection] = {}
        try:
            while True:
                self._tick(conns)
                await asyncio.sleep(EVERY_S)
        finally:
            _close(conns)

    def _tick(self, conns: dict[Engine, sa.Connection]) -> None:
        try:
            for engine, schemas in self._by_database(self.stamps.watched()):
                if engine not in conns:
                    conns[engine] = (
                        database.control_plane_lock_engine(engine)
                        .connect()
                        .execution_options(isolation_level="AUTOCOMMIT")
                    )
                self._read(conns[engine], schemas)
        except (
            Exception
        ) as exc:  # allow-ble: a background loop's boundary -- logged, and the readings lapse
            if not self._failing:
                log.warning(
                    "the access stamps are not being read; from %d s on, requests read them: %s",
                    BOUND_S,
                    exc,
                )
            self._failing = True
            _close(conns)
            return
        if self._failing:
            log.warning("the access stamps are read again")
        self._failing = False


def _close(conns: dict[Engine, sa.Connection]) -> None:
    """Close the watcher's connections: each is its engine's only one."""
    for conn in conns.values():
        conn.invalidate()
        conn.close()
        conn.engine.dispose()
    conns.clear()


_open: tuple[Any, AccessWatch] | None = None
_opening = threading.Lock()


def of(state: Any) -> AccessWatch:
    """This worker's watch of ``state``'s control planes. Opened by the first to ask; a worker that
    serves also runs it (:func:`start`)."""
    global _open
    held = _open
    if held is not None and held[0] is state.admin_db:
        return held[1]
    with _opening:
        if _open is None or _open[0] is not state.admin_db:
            _open = (state.admin_db, AccessWatch(state))
        return _open[1]


def start(state: Any) -> None:
    """Run this worker's watcher until the process's background work is stopped
    (``connection_loop.shutdown_background``). Called at boot, before anything serves."""
    from provisa.core.connection_loop import spawn_long_lived

    spawn_long_lived(of(state).run(), name="access-watch")
