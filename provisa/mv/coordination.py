# Copyright (c) 2026 Kenneth Stott
# Canary: 0f213cfe-b086-49ab-9f92-05de458d62fd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cross-instance MV refresh coordination (REQ-879, REQ-1922).

A region's build of a materialized view is recorded in that region's STATE store
(``mv_build_state``, the region that built it named on the row): the AUTHORITATIVE refresh state
for the region's load-balanced fleet against its materialization store. Every instance of the
region drives its refresh off this row, not its per-instance ``MVRegistry``, so exactly one
instance of a region refreshes a given view at a time — and each region builds, and reports, its
own. The view's definition is the model's (``materialized_views``).

Protocol (leases + fencing, NOT held pessimistic locks):

1. ATOMIC CLAIM — a single conditional UPDATE that BOTH dedups by version (skip when
   ``materialized_input_version`` already == the target REQ-862 input stamp) AND excludes
   concurrent writers (skip when ``status='refreshing'`` and the lease is still valid).
   0 rows updated = skip; 1 row = this instance owns the refresh. This is the per-MV
   election — decentralized, no global leader. A crashed writer's lease expires so the MV
   is reclaimable.

2. HEARTBEAT — ``renew_lease`` extends ``lease_until`` during a long refresh, WHERE the
   caller still owns a live lease.

3. FENCED COMMIT — ``commit_refresh`` finalizes only WHERE ``writer=me`` AND the lease is
   still valid. 0 rows means the lease was lost (slow / crashed-then-revived), so the result
   is DISCARDED — a stale writer can never clobber a newer refresh (fencing token).

Store errors are NOT swallowed — a silent skip would let two writers race, exactly the bug
this requirement fixes. Callers fail loud.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, case, func, insert, literal, null, or_, select, update
from sqlalchemy.exc import IntegrityError

from provisa.core.schema_org import materialized_views as _definitions
from provisa.core.schema_org import mv_build_state as _mvt

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement

    from provisa.core.database import Connection, Database
    from provisa.mv.models import MVDefinition


log = logging.getLogger(__name__)


def _definition(mv: "MVDefinition") -> dict[str, Any]:
    """``mv``'s definition row."""
    return {
        "id": mv.id,
        # A join-pattern view's tables as it was bound to them (source/schema.table), so the
        # record — and an export of it — names exactly the tables it reads (REQ-939).
        "source_tables": [i.label for i in mv.inputs] if mv.inputs else mv.source_tables,
        "target_catalog": mv.target_catalog,
        "target_schema": mv.target_schema,
        "target_table": mv.target_table,
        "refresh_interval": mv.refresh_interval,
        "enabled": mv.enabled,
        "custom_sql": mv.sql,
    }


async def defined(conn: "Connection") -> dict[str, dict[str, Any]]:
    """The definition rows the model holds, by view id."""
    rows = (await conn.execute_core(select(_definitions))).fetchall()
    return {r.id: dict(r._mapping) for r in rows}


async def register_definitions(conn: "Connection", mvs: list["MVDefinition"]) -> None:
    """Write the definition row of each of ``mvs`` the model holds none of, on ``conn``: a part
    of the view's registration, so its first build writes only its build row (REQ-1914)."""
    for mv in mvs:
        # No column updated: a row already there, or written by another worker, is kept.
        await conn.upsert(_definitions, _definition(mv), index_elements=["id"], update_columns=[])


async def redefine(conn: "Connection", held: dict[str, Any], stated: dict[str, Any]) -> None:
    """Bring the definition row ``held`` in step with what its view now states, on ``conn``: the
    integrity checks read the tables a view names from this row (REQ-1918), so one left at an
    earlier definition refuses deleting a table the view no longer reads. A row that already says
    it is not written: any write advances the model stamp (REQ-1914)."""
    if any(held[column] != value for column, value in stated.items()):
        await conn.upsert(_definitions, {"id": held["id"], **stated}, index_elements=["id"])


async def ensure_mv_row(model: "Database", state: "Database", mv: "MVDefinition") -> None:
    """Seed ``mv``'s definition row in the ``model`` store and this region's build row in its
    ``state`` store, each if absent (idempotent).

    The MV registry is in-memory; the build row — the one ``claim_refresh`` runs its atomic
    election on — is created lazily here on the first coordinated refresh. Without it a
    ``shared``-tier MV has no row to claim, so the claim UPDATE matches 0 rows and the MV can
    never refresh (stays STALE forever).

    Dialect-agnostic (the control plane is PostgreSQL in production, SQLite in tests): a plain
    INSERT whose duplicate-key IntegrityError — the row already exists, or a concurrent fleet
    instance seeded it first — is the success case and is passed over."""
    from provisa.core import model_change

    # The definition is the model's: its seeding is a model change, whoever runs the first build
    # (a mutation's scope is joined; the scheduler opens its own). A registered view's was written
    # with its registration (:func:`register_definitions`), and nothing is written here.
    async with model_change.scope(f"seed view {mv.id}"):
        await _insert_if_absent(model, insert(_definitions).values(**_definition(mv)))
    await ensure_build_row(state, mv)


async def ensure_build_row(state: "Database", mv: "MVDefinition") -> None:
    """Seed this region's build row of ``mv`` in its ``state`` store, if absent (idempotent)."""
    from provisa.core import process_region

    build = insert(_mvt).values(mv_id=mv.id, region=process_region.region(), status="stale")
    await _insert_if_absent(state, build)


async def _insert_if_absent(store: "Database", stmt: Any) -> None:
    try:
        async with store.acquire() as conn:
            await conn.execute_core(stmt)
    except IntegrityError:
        pass  # row already present (or seeded concurrently) — the desired end state


# One stable id per process: this instance's fencing/ownership token.
INSTANCE_WRITER: str = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

# A lease long enough to outlive a single refresh step but short enough that a crashed
# writer's claim is reclaimed promptly. Renewed by the heartbeat during a long refresh.
DEFAULT_LEASE_SECONDS: int = 120

# How often one waiting for a claim another refresh holds asks whether it has ended.
CLAIM_POLL_SECONDS: float = 0.25

#: The claims this process holds, by (state store, view): the store, the writer, and the
#: definition version its build writes the stored rows as once it has begun to write them (None
#: before). A process that stops releases each (:func:`release_held`): a build it abandons -- a
#: scheduler job or background build the shutdown does not wait for -- leaves no live lease that
#: keeps the next process from building the view until the lease runs out.
_HELD: dict[tuple[int, str], tuple["Database", str, str | None]] = {}
_HELD_LOCK = threading.Lock()


def _hold(store: "Database", mv_id: str, writer: str, written: str | None) -> None:
    with _HELD_LOCK:
        _HELD[(id(store), mv_id)] = (store, writer, written)


def _drop(store: "Database", mv_id: str, writer: str) -> None:
    with _HELD_LOCK:
        held = _HELD.get((id(store), mv_id))
        if held is not None and held[1] == writer:
            del _HELD[(id(store), mv_id)]


def note_written(store: "Database", mv_id: str, writer: str, definition_version: str) -> None:
    """The build holding ``writer``'s claim on ``mv_id`` has begun to write the stored rows, as
    ``definition_version``: released unfinished, they are no definition's."""
    _hold(store, mv_id, writer, definition_version)


async def release_held(store: "Database", error: str) -> list[str]:
    """Release every claim this process holds on ``store``, as a failed refresh releases its own
    (:func:`release_refresh`, with ``error``): what the process stops with is built by the next
    one at once. The ids of the views released."""
    with _HELD_LOCK:
        mine = [(k, v) for k, v in _HELD.items() if k[0] == id(store)]
        for key, _ in mine:
            del _HELD[key]
    released: list[str] = []
    for (_store_id, mv_id), (_store, writer, written) in mine:
        if await release_refresh(store, mv_id, writer, error, written=written):
            released.append(mv_id)
    return released


#: What the record says the stored rows are of while a build of another definition replaces them.
_BUILDING = "building:"
#: What the record says the stored rows are of once a build has written them and then failed: they
#: are the view's under no definition, its own included. Never NULL, which says rows copied in.
_UNFINISHED = "unfinished:"


def unfinished_build(definition_version: str) -> str:
    """What a record names the rows a build of ``definition_version`` wrote and did not finish."""
    return f"{_UNFINISHED}{definition_version}"


def _of_definition(definition_version: str) -> list[str]:
    """Every value of the record that says the stored rows are, or are being made, those of
    ``definition_version``."""
    return [
        definition_version,
        f"{_BUILDING}{definition_version}",
        f"{_UNFINISHED}{definition_version}",
    ]


def _of_another(definition_version: str) -> "ColumnElement[bool]":
    """Whether the record names no definition, or another than ``definition_version``."""
    held = _mvt.c.materialized_definition_version
    return or_(held.is_(None), held.not_in(_of_definition(definition_version)))


def _log_of(definition_version: str) -> "ColumnElement[bool]":
    """Whether the record names ``definition_version``'s SQL, whatever versions of its sources it
    names (``Definition.version``: the part before ``:``): what a bitemporal view's log is of
    (REQ-2131). A source moved to another place or account gives its rows another definition, and
    leaves the columns of the versions logged before the view's (REQ-1914)."""
    own = definition_version.split(":", 1)[0]
    held = _mvt.c.materialized_definition_version
    return or_(
        held.in_(_of_definition(own)),
        *(
            held.startswith(f"{mark}{own}:", autoescape=True)
            for mark in ("", _BUILDING, _UNFINISHED)
        ),
    )


def _log_of_another(definition_version: str) -> "ColumnElement[bool]":
    """Whether the record names no definition, or another SQL than ``definition_version``'s
    (:func:`_log_of`)."""
    held = _mvt.c.materialized_definition_version
    return or_(held.is_(None), ~_log_of(definition_version))


async def claim_refresh(
    store: Database,
    mv_id: str,
    writer: str,
    target_input_version: str | None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    *,
    definition_version: str,
    replaces: str | None = None,
) -> bool:
    """Atomically claim this region's refresh of ``mv_id`` for ``writer`` (``store``: the
    region's state store).

    Returns True iff this instance won the per-MV election (exactly one caller can). The
    single conditional UPDATE:
      - dedups: only when ``materialized_input_version`` differs from ``target_input_version``, or
        the rows were built from another definition than ``definition_version`` (skip a refresh
        that would re-materialize the already-written version). When the
        target version is unknown (None) the dedup clause is dropped — mutual exclusion still
        holds.
      - excludes concurrent writers: claimable only when not currently refreshing under a
        still-valid lease (``lease_until IS NULL`` or ``lease_until <= now`` counts as free,
        so a crashed writer's stale claim is reclaimed).
      - never replaces a finished build of another definition than ``definition_version`` but the
        one named ``replaces``: a caller names it once it has found its model is the one stored
        (:func:`model_current`). A worker that has not loaded a redefinition yet cannot claim, nor
        overwrite, the build of the definition of now; and a build that ends between that check and
        the claim leaves a record the claim no longer matches.
    """
    now = datetime.now(UTC)
    lease_until = now + timedelta(seconds=lease_seconds)
    conds = [
        _mvt.c.mv_id == mv_id,
        # Free unless another writer holds a live lease.
        or_(
            _mvt.c.status != "refreshing",
            _mvt.c.lease_until.is_(None),
            _mvt.c.lease_until <= now,
        ),
    ]
    held = _mvt.c.materialized_definition_version
    of_no_finished_build = [
        held.is_(None),
        held == definition_version,
        held.startswith(_BUILDING, autoescape=True),
        held.startswith(_UNFINISHED, autoescape=True),
    ]
    if replaces is not None:
        of_no_finished_build.append(held == replaces)
    conds.append(or_(*of_no_finished_build))
    if target_input_version is not None:
        # Dedup: skip when the store already holds this exact input version, as defined now.
        conds.append(
            or_(
                _mvt.c.materialized_input_version.is_distinct_from(target_input_version),
                _mvt.c.materialized_definition_version.is_distinct_from(definition_version),
            )
        )
    stmt = (
        update(_mvt)
        .where(and_(*conds))
        .values(
            status="refreshing",
            writer=writer,
            lease_until=lease_until,
            # From here the stored rows are no definition's: a build that fails part-way leaves
            # neither the rows it found nor its own, so the record names neither.
            materialized_definition_version=case(
                (
                    _mvt.c.materialized_definition_version == definition_version,
                    _mvt.c.materialized_definition_version,
                ),
                else_=literal(f"{_BUILDING}{definition_version}"),
            ),
            # REQ-2131: nor is it known from when its log holds the definition's versions.
            log_since=case((_log_of_another(definition_version), null()), else_=_mvt.c.log_since),
        )
    )
    async with store.acquire() as conn:
        result = await conn.execute_core(stmt)
    if result.rowcount == 1:
        _hold(store, mv_id, writer, None)
        return True
    return False


async def claim_holder(store: Database, mv_id: str) -> str | None:
    """The writer holding a live claim on ``mv_id`` in this region (``store``: its state store):
    the one that keeps :func:`claim_refresh` from winning it. None when no refresh holds it."""
    async with store.acquire() as conn:
        row = (
            await conn.execute_core(
                select(_mvt.c.writer).where(
                    _mvt.c.mv_id == mv_id,
                    _mvt.c.status == "refreshing",
                    _mvt.c.lease_until > datetime.now(UTC),
                )
            )
        ).first()
    return None if row is None else row.writer


async def wait_for_claim(store: Database, mv_id: str) -> None:
    """Return once no refresh holds a live claim on ``mv_id``: its holder committed or released
    it, or -- a process that crashed holding it -- its lease ran out."""
    waited_for: str | None = None
    while (holder := await claim_holder(store, mv_id)) is not None:
        if holder != waited_for:
            log.info("MV %s: waiting for %s's refresh of it", mv_id, holder)
            waited_for = holder
        await asyncio.sleep(CLAIM_POLL_SECONDS)


async def renew_lease(
    store: Database,
    mv_id: str,
    writer: str,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> bool:
    """Heartbeat: extend the lease during a long refresh. Returns False if the lease was
    already lost (a competing reclaim won), signalling the caller to abort and discard."""
    now = datetime.now(UTC)
    lease_until = now + timedelta(seconds=lease_seconds)
    stmt = (
        update(_mvt)
        .where(
            _mvt.c.mv_id == mv_id,
            _mvt.c.writer == writer,
            _mvt.c.lease_until >= now,
        )
        .values(lease_until=lease_until)
    )
    async with store.acquire() as conn:
        result = await conn.execute_core(stmt)
    return result.rowcount == 1


async def commit_refresh(
    store: Database,
    mv_id: str,
    writer: str,
    *,
    row_count: int,
    input_version: str | None,
    definition_version: str | None,
    snapshot_id: str | None,
    unchanged: bool = False,
    log_since: str | None = None,
) -> bool:
    """Fenced commit: finalize the shared row ONLY while this instance still owns a live
    lease. Returns False when the lease was lost — the caller must DISCARD its result rather
    than let a stale writer clobber a newer refresh. ``unchanged``: the refresh found nothing to
    build, so the rows stay those of the build recorded before it (``built_at``). ``log_since``: from
    when the view's log holds the versions of ``definition_version`` (REQ-2131), None to leave what
    the claim left."""
    now = datetime.now(UTC)
    learned = {} if log_since is None else {"log_since": log_since}
    stmt = (
        update(_mvt)
        .where(
            _mvt.c.mv_id == mv_id,
            _mvt.c.writer == writer,
            _mvt.c.lease_until >= now,
        )
        .values(
            status="fresh",
            last_refresh_at=now,
            built_at=func.coalesce(_mvt.c.built_at, now) if unchanged else now,
            row_count=row_count,
            last_error=None,
            materialized_input_version=input_version,
            materialized_definition_version=definition_version,
            snapshot_id=snapshot_id,
            writer=None,
            lease_until=None,
            **learned,
        )
    )
    async with store.acquire() as conn:
        result = await conn.execute_core(stmt)
    # Committed, or its lease lost: either way the claim is no longer this writer's to release.
    _drop(store, mv_id, writer)
    return result.rowcount == 1


async def release_refresh(
    store: Database,
    mv_id: str,
    writer: str,
    error: str | None,
    *,
    written: str | None = None,
) -> bool:
    """Release a claim without a successful commit (refresh failed). Clears the lease and
    marks the row stale so the next instance can reclaim immediately. Fenced on ``writer`` so
    a superseded writer never resets a row a newer claim already owns. ``written``: the definition
    version of a build that failed after it wrote the stored rows, which are then no definition's
    (:func:`unfinished_build`); None for one that wrote nothing, whose record stays as it was."""
    values: dict[str, Any] = {
        "status": "stale",
        "last_error": error,
        "writer": None,
        "lease_until": None,
    }
    if written is not None:
        values["materialized_definition_version"] = unfinished_build(written)
    stmt = update(_mvt).where(_mvt.c.mv_id == mv_id, _mvt.c.writer == writer).values(**values)
    async with store.acquire() as conn:
        result = await conn.execute_core(stmt)
    _drop(store, mv_id, writer)
    return result.rowcount == 1


async def fresh_builds(store: Database, mv_ids: list[str]) -> dict[str, dict[str, Any]]:
    """This region's build rows of ``mv_ids`` that are fresh, by view id."""
    async with store.acquire() as conn:
        rows = await conn.execute_core(
            select(_mvt).where(_mvt.c.mv_id.in_(sorted(mv_ids)), _mvt.c.status == "fresh")
        )
        return {r._mapping["mv_id"]: dict(r._mapping) for r in rows.fetchall()}


async def record_build(
    store: Database,
    mv_id: str,
    *,
    row_count: int | None = None,
    error: str | None = None,
    definition_version: str | None = None,
    unchanged: bool = False,
) -> None:
    """Record on this region's ``mv_build_state`` row a build of ``mv_id`` the event loop ran
    (REQ-1922): it is the region's one builder of the view, so no lease is taken. A build is
    ``fresh`` as of now, with its rows when known (``row_count`` None keeps those recorded) and the
    definition they were built from (``definition_version``, None for one that failed); one
    that failed is ``stale`` with ``error``, keeping when it was last built. One that found nothing
    to build (``unchanged``) is fresh with the rows of the build before it, which keeps its time
    (``built_at``). Another region reads
    the row to know whether the view's copy here is built (``query_residency.read_home_view``)."""
    from provisa.core import process_region

    values: dict[str, Any] = {"mv_id": mv_id, "region": process_region.region()}
    if error is not None:
        values.update(status="stale", last_error=error)
    else:
        now = datetime.now(UTC)
        values.update(status="fresh", last_refresh_at=now, last_error=None)
        if not unchanged:
            values["built_at"] = now
        values["materialized_definition_version"] = definition_version
        if row_count is not None:
            values["row_count"] = row_count
    async with store.acquire() as conn:
        if definition_version is not None:
            # REQ-2131: what is known of the log is known of the definition recorded, no other.
            await conn.execute_core(
                update(_mvt)
                .where(_mvt.c.mv_id == mv_id, _log_of_another(definition_version))
                .values(log_since=None)
            )
        await conn.upsert(_mvt, values, index_elements=["mv_id"])
        if unchanged:
            # A view whose first build had nothing to write was built by it.
            await conn.execute_core(
                update(_mvt)
                .where(_mvt.c.mv_id == mv_id, _mvt.c.built_at.is_(None))
                .values(built_at=values["last_refresh_at"])
            )


async def built_at(store: Database, mv_ids: list[str]) -> dict[str, datetime]:
    """When the build each of ``mv_ids``' stored rows are from completed, by this region's record;
    a view it records no build of is left out (REQ-1920)."""
    async with store.acquire() as conn:
        rows = await conn.execute_core(
            select(_mvt.c.mv_id, _mvt.c.built_at).where(
                _mvt.c.mv_id.in_(sorted(mv_ids)), _mvt.c.built_at.is_not(None)
            )
        )
    return {r.mv_id: r.built_at for r in rows.fetchall()}


async def stored_version(store: Database, mv_id: str) -> str | None:
    """The version of the definition this region's stored rows of ``mv_id`` were built from, as its
    record (``store``: the region's state store) gives it: ``building:<version>`` while a build of
    that version replaces them, ``unfinished:<version>`` once one has written them and failed; None
    where the record names none (no build, or rows copied in)."""
    async with store.acquire() as conn:
        row = (
            await conn.execute_core(
                select(_mvt.c.materialized_definition_version).where(_mvt.c.mv_id == mv_id)
            )
        ).first()
    return None if row is None else row.materialized_definition_version


async def log_since(store: Database, mv_id: str, definition_version: str) -> str | None:
    """From when the log of ``mv_id`` holds the versions of ``definition_version`` (REQ-2131), by
    this region's record: the append stamp of its first build (ISO 8601), or ``LOG_WHOLE``; None
    when the record does not say, or says it of another definition's SQL (:func:`_log_of`)."""
    async with store.acquire() as conn:
        row = (
            await conn.execute_core(
                select(_mvt.c.log_since).where(
                    _mvt.c.mv_id == mv_id,
                    _log_of(definition_version),
                )
            )
        ).first()
    return None if row is None else row.log_since


async def begin_log(store: Database, mv_id: str, definition_version: str) -> None:
    """Record that a build the event loop runs of ``definition_version`` begins to append to the
    log of ``mv_id`` (REQ-2131), as :func:`claim_refresh` does for a claimed one. A log recorded as
    another definition's is from here no definition's until the build has ended, whatever ends
    it."""
    stmt = (
        update(_mvt)
        .where(_mvt.c.mv_id == mv_id, _of_another(definition_version))
        .values(
            materialized_definition_version=unfinished_build(definition_version),
            log_since=case((_log_of_another(definition_version), null()), else_=_mvt.c.log_since),
        )
    )
    async with store.acquire() as conn:
        await conn.execute_core(stmt)


async def record_log_since(
    store: Database, mv_id: str, definition_version: str, since: str
) -> None:
    """Record from when the log of ``mv_id`` holds the versions of ``definition_version``, once a
    build of it has appended (:func:`begin_log`)."""
    stmt = (
        update(_mvt)
        .where(
            _mvt.c.mv_id == mv_id,
            _mvt.c.materialized_definition_version.in_(_of_definition(definition_version)),
        )
        .values(log_since=since)
    )
    async with store.acquire() as conn:
        await conn.execute_core(stmt)


async def forget_log(store: Database, mv_id: str) -> None:
    """Record that nothing is known of the log of ``mv_id`` (REQ-2131): a build appends to it that
    this region's record does not hold."""
    async with store.acquire() as conn:
        await conn.execute_core(update(_mvt).where(_mvt.c.mv_id == mv_id).values(log_since=None))


def finished_build_of_another(version: str | None, definition_version: str) -> bool:
    """Whether a record naming ``version`` holds the finished build of another definition than
    ``definition_version``."""
    return version != definition_version and names_finished_build(version)


def names_finished_build(version: str | None) -> bool:
    """Whether a record naming ``version`` says its stored rows are a finished build's, whatever
    its last refresh said: one that failed having written nothing leaves it (:func:`release_refresh`).
    Not so while a build replaces them, nor once one has written them and failed."""
    return version is not None and not version.startswith((_BUILDING, _UNFINISHED))


async def model_current(model: Database) -> bool:
    """Whether this process holds the org's model as ``model`` (its model store) holds it now: its
    schema build read the ``build`` stamp stored there (REQ-1914). A worker behind it has not yet
    loaded a change to some view's definition."""
    from provisa.api.app import state
    from provisa.core import config_stamp

    stored = (await config_stamp.read(model))[config_stamp.BUILD]
    return state._active_runtime().build_stamp == stored


async def recorded_builds(store: Database, mv_ids: list[str]) -> dict[str, str | None]:
    """``{view id: the definition version its stored rows were built from}`` for each of ``mv_ids``
    this region's record says was built. None: rows copied in with their record from another org's
    store (a demo's seed, a sandbox's template), whose versions are that org's."""
    async with store.acquire() as conn:
        rows = await conn.execute_core(
            select(_mvt.c.mv_id, _mvt.c.materialized_definition_version).where(
                _mvt.c.mv_id.in_(sorted(mv_ids)), _mvt.c.last_refresh_at.is_not(None)
            )
        )
    return {r.mv_id: r.materialized_definition_version for r in rows.fetchall()}


async def record_copied_definition(store: Database, mv_id: str, definition_version: str) -> None:
    """Record rows copied in as of ``definition_version``, the definition the model they were
    copied in with gives the view; a build recorded meanwhile keeps its own."""
    async with store.acquire() as conn:
        await conn.execute_core(
            update(_mvt)
            .where(_mvt.c.mv_id == mv_id, _mvt.c.materialized_definition_version.is_(None))
            .values(materialized_definition_version=definition_version)
        )
