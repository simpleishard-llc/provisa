# Copyright (c) 2026 Kenneth Stott
# Canary: 81863426-3643-4136-9a09-35207da43934
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The state store's record of each replica (REQ-1920, REQ-1912, REQ-826, REQ-1915).

``replica_state`` holds one row per replica of a source table, keyed by the table's registered
identity ``(source_id, schema_name, table_name)`` -- and, for the replica a calling region reads of
a homed table (REQ-1921), that calling region as well: each calling region has its own record in
the home region's store. It is STATE, not model: nothing declares it,
the runtime derives it while making the estate match the model, and every worker and node shares
it. A table promoted in one process is promoted for all of them; a build started on one node is
seen as running by every other.

This module is the state store for that table: the one place it is read and written. The build
runner, the read path, the admin panel and the triggers ask this module; a test fails the build
when anything else writes the table.

Two things live on the row:

- the PROMOTED flag, the automatic-promotion decision;
- the replica's BUILD: whether one is requested, running or failed, how far the running one has
  got, when the replica was last completed, when its next refresh is due, the last error and
  which process is building it. A build is REQUESTED by writing the row; nothing that requests
  a build copies anything. A second request for a replica whose build is already requested or
  running changes nothing: it joins that build. A replica EXISTS when ``completed_at`` is set,
  whatever ``build_state`` says, so a refresh that is requested, running or failed leaves the
  previous replica readable.

Because it is state:

- It is derived and discardable. Emptying the table loses no information. What it costs: every
  replica is requested again by the boot request and rebuilt once (the store's copy is not
  trusted without its record), a promoted table is read live until it crosses its threshold
  again, and each rebuilt replica ripples once to what depends on it because its content hash
  is gone. Nothing may depend on a row surviving: a missing row means "no replica, no build".
- A change to it never causes a model reload. Other processes learn of it through the
  replica-state stamp, which is separate from the model stamp.
- It is not part of a configuration export and is not copied to another environment
  (``provisa.core.env_classes`` classifies the table ``NEVER_RUNTIME``: never copied, it belongs
  to the environment that produced it).
"""

# Requirements: REQ-1920, REQ-1912, REQ-826, REQ-238, REQ-1915

from __future__ import annotations

from provisa.core.read_refusal import ReadRefused

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from sqlalchemy import (
    ARRAY,
    Text,
    and_,
    bindparam,
    case,
    delete,
    func,
    insert,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.exc import IntegrityError

from provisa.core import config_stamp
from provisa.core.schema_org import mv_build_state, replica_build_log, replica_state
from provisa.federation.data_replicator import SOURCE_ANSWERED_NO_ROWS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from provisa._encoders import freshness
    from provisa.federation.data_replicator import BuildNote

    from provisa.core.database import Connection
    from provisa.core.source_indexes import TableIndexes

_t = replica_state.c

#: A replica's key: the registered identity of its table, ``(source_id, schema_name,
#: table_name)``; for the replica a calling region reads of a homed table (REQ-1921), that
#: identity and the calling region, ``(source_id, schema_name, table_name, for_region)``. A table's
#: own replica -- one naming no region, or a homed table's read in its home region -- keeps the
#: three-part key.
ReplicaKey = tuple[str, str, str] | tuple[str, str, str, str]
#: A table's registered identity: the key of its own replica. Hot promotion (REQ-826) is a
#: decision about a table, so it is recorded on its own replica alone.
TableKey = tuple[str, str, str]

#: What the store holds in ``for_region`` for a table's own replica: a primary-key column cannot be
#: NULL, and '' names no region (REQ-1921).
NO_CALLING_REGION = ""


def replica_key(
    source_id: str, schema_name: str, table_name: str, *, for_region: str | None = None
) -> ReplicaKey:
    """The key of the replica of ``source_id``'s table ``schema_name.table_name``: the table's own
    replica when ``for_region`` is None, else the one the calling region ``for_region`` reads of
    the homed table, built in its home region (REQ-1921)."""
    if for_region is None:
        return (source_id, schema_name, table_name)
    if not for_region:
        raise ValueError("a calling region is named by its id; '' names no region")
    return (source_id, schema_name, table_name, for_region)


def calling_region(key: ReplicaKey) -> str | None:
    """The calling region the replica ``key`` is built for (REQ-1921); None for a table's own."""
    return key[3] if len(key) == 4 else None


def _stored_region(key: ReplicaKey) -> str:
    """``key``'s calling region as the store holds it (:data:`NO_CALLING_REGION` for none)."""
    region = calling_region(key)
    return NO_CALLING_REGION if region is None else region


def _key_of(source_id: str, schema_name: str, table_name: str, for_region: str) -> ReplicaKey:
    """The key of a stored row: its calling region read back from the store's form."""
    return replica_key(
        source_id,
        schema_name,
        table_name,
        for_region=None if for_region == NO_CALLING_REGION else for_region,
    )


def _row_key(row: "dict[str, Any]") -> ReplicaKey:
    """The key of a whole record given as a dict (a seed's, a copy's). A record that gives no
    ``for_region`` is inserted with the column's default, :data:`NO_CALLING_REGION`: the table's
    own replica, as every record written before REQ-1921's calling regions is."""
    return _key_of(
        row["source_id"],
        row["schema_name"],
        row["table_name"],
        row["for_region"] if "for_region" in row else NO_CALLING_REGION,
    )


async def set_promoted(conn: "Connection", key: TableKey, promoted: bool) -> bool:
    """Record that the table ``key`` is (or is no longer) promoted. The one write site of the
    promoted flag. True when the flag changed.

    A change is one of the two transitions that move a table between its live read and its
    replica (the other is ``mark_first_completion``): it advances the replica-state stamp in
    the same transaction, so every process republishes its routes. Demotion takes the table
    out of ``serving_keys`` at once; its replica is left for the replicator to retire."""
    source_id, schema_name, table_name = key
    async with conn.transaction():
        row = (await conn.execute_core(select(replica_state.c.promoted).where(_is(key)))).fetchone()
        if (bool(row[0]) if row is not None else False) == promoted:
            return False
        values = {
            "source_id": source_id,
            "schema_name": schema_name,
            "table_name": table_name,
            "for_region": NO_CALLING_REGION,
            "promoted": promoted,
        }
        if promoted:
            values["promoted_at"] = datetime.now(UTC)
        await conn.upsert(
            replica_state,
            values,
            index_elements=["source_id", "schema_name", "table_name", "for_region"],
        )
        await config_stamp.advance(conn, config_stamp.REPLICA)
    return True


async def promoted_keys(conn: "Connection") -> frozenset[TableKey]:
    """The tables currently promoted."""
    result = await conn.execute_core(
        select(_t.source_id, _t.schema_name, _t.table_name).where(_promoted_table())
    )
    return frozenset((r[0], r[1], r[2]) for r in result.fetchall())


def _promoted_table() -> Any:
    """A promoted table's own replica: promotion is recorded on no calling region's (REQ-1921)."""
    return and_(_t.promoted.is_(True), _t.for_region == NO_CALLING_REGION)


async def promotion(
    conn: "Connection", store: "Callable[[], str]"
) -> tuple[frozenset[TableKey], frozenset[TableKey]]:
    """``(promoted, serving)``: the tables that passed their Hot threshold (REQ-826), and those
    of them whose replica exists in the store ``store`` identifies
    (``replica_builds.store_identity``) — the ones whose reads go to their replica. A promoted
    table that is not serving is read live while its replica is built; a replica built in
    another engine's store is not one this engine can read."""
    result = await conn.execute_core(
        select(
            replica_state.c.source_id,
            replica_state.c.schema_name,
            replica_state.c.table_name,
            replica_state.c.completed_at,
            replica_state.c.built_store,
        ).where(_promoted_table())
    )
    rows = result.fetchall()
    built = [r for r in rows if r[3] is not None]
    # ``store`` is asked only when a promoted table has a completed build to place: a deployment
    # with nothing promoted needs no store, and may have none (an engine that is not its own
    # store, with none configured) — its registry is read all the same.
    here = store() if built else None
    return (
        frozenset((r[0], r[1], r[2]) for r in rows),
        frozenset((r[0], r[1], r[2]) for r in built if r[4] == here),
    )


async def serving_keys(conn: "Connection", store: str) -> frozenset[TableKey]:
    """The promoted tables served from their replica in ``store`` (see :func:`promotion`)."""
    return (await promotion(conn, lambda: store))[1]


async def mark_first_completion(
    conn: "Connection", key: ReplicaKey, store: str, *, kept_for_good: bool
) -> bool:
    """Called by ``record_completed``, inside its transaction, BEFORE it writes the completion:
    whether this completion is the one that makes a PROMOTED table's replica, or the replica of
    a table KEPT FOR GOOD (``kept_for_good``: its cache_ttl never expires, REQ-2031), readable
    in ``store`` for the first time — and if so, advance the replica-state stamp, so every
    process moves the table's reads onto the replica (a kept table's reads stop asking its
    source: ``ReplicaRoutes.kept_for_good`` holds it from that publication on).

    False, and no stamp, for any other table (Always and load-protected tables are addressed at
    their replica from the moment the setting is saved: nothing about their route changes when
    a build completes) and for every refresh after the first."""
    row = (
        await conn.execute_core(
            select(replica_state.c.promoted, replica_state.c.completed_at, _t.built_store).where(
                _is(key)
            )
        )
    ).fetchone()
    if row is None or not (row[0] or kept_for_good):
        return False
    if row[1] is not None and row[2] == store:
        return False
    await config_stamp.advance(conn, config_stamp.REPLICA)
    return True


# -- the replica's build (REQ-1915) ----------------------------------------------------------

IDLE = "idle"
REQUESTED = "requested"
BUILDING = "building"
FAILED = "failed"


@dataclass(frozen=True)
class ModelLoaded:
    """The model a process builds replicas under: its stamp (None: loaded with none)."""

    stamp: int | None


# Why a build was requested.
REASON_MODEL = "model"  # the model declares a replica that has no completed build
REASON_DEFINITION = "definition"  # the table's definition changed since the last build
REASON_HOT = "hot"
REASON_REFRESH = "refresh"
REASON_OPERATOR = "operator"
REASON_READ = "read"
REASON_WRITE = "write"  # REQ-1924: the table was just written through Provisa
#: The table's rows changed at its source. A build already running when one of these arrives
#: may have read past the change, so the replica is built again once that build completes.
CHANGE_REASONS = (REASON_REFRESH, REASON_WRITE)
REASONS = (
    REASON_MODEL,
    REASON_DEFINITION,
    REASON_HOT,
    REASON_REFRESH,
    REASON_OPERATOR,
    REASON_READ,
    REASON_WRITE,
)

#: The build method of a build that applied changes to the replica it had (REQ-874).
DELTA_METHOD = "delta"


@dataclass(frozen=True)
class ReplicaRecord:
    """One replica's row, as read."""

    key: ReplicaKey
    build_state: str
    requested_at: datetime | None
    requested_reason: str | None
    build_started_at: datetime | None
    build_holder: str | None
    build_method: str | None
    rows_copied: int | None
    completed_at: datetime | None
    next_refresh_at: datetime | None
    content_hash: str | None
    built_store: str | None
    last_error: str | None
    failed_at: datetime | None
    waiting_on: str | None
    definition_hash: str | None
    built_columns: list | None
    model_stamp: int | None
    load_kind: str | None
    retired_at: datetime | None
    last_error_code: str | None = None
    last_error_params: dict | None = None
    failed_attempts: int = 0
    feed_down_since: datetime | None = None
    feed_error: str | None = None
    delta_cursor: Any = None
    delta_skipped: str | None = None
    #: What the last completed build had to say of the copy it made, when it had anything.
    #: What the last completed build had to say: [{"code", "params"}], empty when nothing.
    build_notes: list = field(default_factory=list)
    #: When the table's probe last found the source unchanged since the build; None: not since.
    verified_at: datetime | None = None
    #: What a running build is waiting out: {"by", "seconds", "until"}; None when it is not.
    build_wait: dict | None = None
    #: The rows of the last build that copied the whole table; None: there has been none. It
    #: outlives the start of the next build, whose progress is measured against it.
    completed_rows: int | None = None
    #: How far a build that lands a part at a time has got: {"done", "total", "unit", "first",
    #: "wrote"}; "wrote" says it has written to the replica in place. None for any other build
    #: and once a build has completed; a failed build leaves it, so the record still says the
    #: copy holds parts of a pass that never ended (REQ-860: such a copy may be mixed).
    build_progress: dict | None = None
    #: REQ-2015: the indexes the standing landing asked for and how each stands:
    #: {"for", "wanted": [{"name", "columns", "primary"}], "built": [name], "failed": {name:
    #: {"error", "code", "columns"}}}, and from a PostgreSQL store, once one is built, "told":
    #: what its catalog tells of the copy's indexes and its columns' types (REQ-2404,
    #: ``source_indexes.TableIndexes.as_record``). None: the landing asked for none.
    index_state: dict | None = None
    #: REQ-855: what the source's probe answered just before the build this copy came from read
    #: it; None: the build asked no probe, or the probe gave no token.
    source_token: str | None = None

    @property
    def partial(self) -> bool:
        """Whether the replica can be read while its first build is still filling it: it
        holds the parts landed so far and says how far it has got."""
        return (
            self.build_state == BUILDING
            and self.completed_at is not None
            and self.build_progress is not None
            and bool(self.build_progress.get("first"))
        )

    @property
    def written_in_place(self) -> bool:
        """Whether a pass that keeps the replica in place a part at a time (``mail_units``) has
        written to it since its last completed build. A build that copies aside and swaps in, or
        applies its changes in one transaction, never leaves a copy of two builds; such a pass
        that did not end does: the copy may hold parts of it beside parts of the build before
        (REQ-860, amended 2026-12-14: a copy that may be mixed is not served)."""
        return bool(self.build_progress and self.build_progress.get("wrote"))

    @property
    def current_at(self) -> datetime | None:
        """As of when the copy is known to hold what its source holds: its build's completion,
        or the later moment its probe found the source unchanged (REQ-855). What a reader's
        tolerance of age is measured from. None: there is no copy."""
        if self.completed_at is None or self.verified_at is None:
            return self.completed_at
        return max(self.completed_at, self.verified_at)

    @property
    def asked_by_operator(self) -> bool:
        """Whether the build running now was asked for by an operator: the request is one made
        since the copy last completed. A request's reason stays on the record after its build, so
        a refresh that falls due later is not taken for the operator's."""
        return (
            self.requested_reason == REASON_OPERATOR
            and self.requested_at is not None
            and (self.completed_at is None or self.requested_at > self.completed_at)
        )

    @property
    def holds_rows(self) -> bool:
        """Whether the copy holds rows, as its builds recorded: after a delta, unless that delta
        emptied it (it clears the cursor); after a whole build, its count. A build that kept the
        copy changes neither (:func:`record_completed`)."""
        if self.build_method == DELTA_METHOD:
            return self.delta_cursor is not None
        return bool(self.completed_rows)

    @property
    def answered_no_rows(self) -> bool:
        """Whether the last completed build kept the copy because its source answered no rows
        (REQ-926): the count of empty answers in a row stands at one."""
        return any(note.get("code") == SOURCE_ANSWERED_NO_ROWS for note in self.build_notes)

    @property
    def exists(self) -> bool:
        """Whether a build of this replica has ever completed, in any store."""
        return self.completed_at is not None

    def exists_in(self, store: str) -> bool:
        """Whether there is a replica to read in the store ``store`` identifies. A record is one
        per table, not per engine: a replica built in another engine's store (the deployment
        was moved to a different engine or store) is not one this engine can read."""
        return self.completed_at is not None and self.built_store == store


_COLUMNS = (
    _t.source_id,
    _t.schema_name,
    _t.table_name,
    _t.build_state,
    _t.requested_at,
    _t.requested_reason,
    _t.build_started_at,
    _t.build_holder,
    _t.build_method,
    _t.rows_copied,
    _t.completed_at,
    _t.next_refresh_at,
    _t.content_hash,
    _t.built_store,
    _t.last_error,
    _t.failed_at,
    _t.waiting_on,
    _t.definition_hash,
    _t.built_columns,
    _t.model_stamp,
    _t.load_kind,
    _t.retired_at,
    _t.last_error_code,
    _t.last_error_params,
    _t.failed_attempts,
    _t.feed_down_since,
    _t.feed_error,
    _t.delta_cursor,
    _t.delta_skipped,
    _t.build_notes,
    _t.verified_at,
    _t.completed_rows,
    _t.build_wait,
    _t.build_progress,
    _t.index_state,
    _t.for_region,
    _t.source_token,
)


def _aware(value: datetime | None) -> datetime | None:
    # A control plane without a timezone-aware column type (SQLite) hands back a naive value;
    # every stamp here is written in UTC.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _record(row: Any) -> ReplicaRecord:
    return ReplicaRecord(
        key=_key_of(row[0], row[1], row[2], row[35]),
        build_state=row[3],
        requested_at=_aware(row[4]),
        requested_reason=row[5],
        build_started_at=_aware(row[6]),
        build_holder=row[7],
        build_method=row[8],
        rows_copied=row[9],
        completed_at=_aware(row[10]),
        next_refresh_at=_aware(row[11]),
        content_hash=row[12],
        built_store=row[13],
        last_error=row[14],
        failed_at=_aware(row[15]),
        waiting_on=row[16],
        definition_hash=row[17],
        built_columns=row[18],
        model_stamp=row[19],
        load_kind=row[20],
        retired_at=_aware(row[21]),
        last_error_code=row[22],
        last_error_params=row[23],
        failed_attempts=row[24],
        feed_down_since=_aware(row[25]),
        feed_error=row[26],
        delta_cursor=row[27],
        delta_skipped=row[28],
        # NULL is a replica no build has completed for, which has no notes.
        build_notes=row[29] if row[29] is not None else [],
        verified_at=_aware(row[30]),
        completed_rows=row[31],
        build_wait=row[32],
        build_progress=row[33],
        index_state=row[34],
        source_token=row[36],
    )


def believes_no_rows(record: ReplicaRecord | None, store: str) -> bool:
    """Whether a build of the replica ``record`` describes empties its copy when the source
    answers no rows without an error (REQ-926, amended 2026-12-12: an empty answer is believed the
    second time). THE one place this is decided, for a whole copy and for a delta alike.

    Believed: when there is no copy in ``store`` to keep, or it holds no rows (nothing is kept
    and nothing counted); when an operator asked for this build;
    and when the last completed build already kept the copy on an empty answer. Otherwise the
    copy is kept and the build completes with the note :data:`SOURCE_ANSWERED_NO_ROWS`
    (:func:`record_completed`). The count is that note on the shared record, so it survives a
    restart and is the same on every worker: a completed build with rows replaces the notes and
    starts the count again, and a failed one (:func:`record_failed`) leaves them, so a read that
    fails never counts."""
    if record is None or not record.exists_in(store) or not record.holds_rows:
        return True
    return record.asked_by_operator or record.answered_no_rows


async def add_note(conn: "Connection", key: ReplicaKey, note: "BuildNote") -> None:
    """Add ``note`` to what the last completed build of ``key`` had to say: something learnt of
    the build after its completion was recorded."""
    kept = (await conn.execute_core(select(_t.build_notes).where(_is(key)))).scalar_one_or_none()
    said = [*(kept or []), {"code": note.code, "params": note.params}]
    await conn.execute_core(update(replica_state).where(_is(key)).values(build_notes=said))


def _is(key: ReplicaKey) -> Any:
    return and_(
        _t.source_id == key[0],
        _t.schema_name == key[1],
        _t.table_name == key[2],
        _t.for_region == _stored_region(key),
    )


def _among(keys: "list[ReplicaKey]") -> Any:
    """The records of ``keys``, on a store other than PostgreSQL (there: :func:`_listed`). One
    statement however many they are: a test for each key made a statement of its own for every
    number of keys, and the engine keeps each one it has compiled (REQ-2149)."""
    return tuple_(_t.source_id, _t.schema_name, _t.table_name, _t.for_region).in_(
        [(*key[:3], _stored_region(key)) for key in keys]
    )


class ReplicaBuilding(TimeoutError):
    """A read's deadline passed while the replica it needs was still being built -- or, given
    ``unstarted_in``, while its build stood requested in that region (its table's home, REQ-1921)
    and no node there had started it: the message says which, so a build nobody runs is never
    reported as one that is running."""

    def __init__(
        self, replica: str, running_for: float, *, unstarted_in: str | None = None
    ) -> None:
        self.replica = replica
        self.running_for = running_for
        self.unstarted_in = unstarted_in
        if unstarted_in is not None:
            super().__init__(
                f"the replica of {replica} is not built: its build was requested in region "
                f"{unstarted_in!r} {running_for:.0f}s ago and no node of that region has started "
                "it; only that region's nodes build it"
            )
            return
        super().__init__(
            f"the replica of {replica} is still being built (running for {running_for:.0f}s); "
            "the build continues, and a read succeeds once it has finished"
        )


class ReplicaBuildFailed(ReadRefused):
    """The build of a replica a read needs failed: the read is refused, naming the table and the
    build's own error; it never reads what the failed build left standing (REQ-1661). The
    statement is good and the server has not failed — the table cannot be built until what the
    error names is put right."""

    code = "query.replica_build_failed"

    def __init__(self, replica: str, error: str | None) -> None:
        self.replica = replica
        self.error = error
        reason = error or "the build recorded no error"
        self.params = {"table": replica, "reason": reason}
        super().__init__(f"the replica of {replica} could not be built: {reason}")


class ReplicaNotLanded(ReadRefused):
    """A read of a table whose cache_ttl never expires (-1) found no replica of it (REQ-2031).
    Such a table is read only from its replica, and a read never sends anything to its source:
    the read is refused, naming the table, until the table has landed."""

    code = "query.replica_not_landed"

    def __init__(self, replica: str) -> None:
        self.replica = replica
        self.params = {"table": replica}
        super().__init__(
            f"{replica} never expires and has not landed yet, so it has no replica to answer "
            "from; a read never asks its source for it"
        )


async def read(conn: "Connection", key: ReplicaKey) -> ReplicaRecord | None:
    """The record of the replica ``key``, or None when it has none."""
    row = (await conn.execute_core(select(*_COLUMNS).where(_is(key)))).fetchone()
    return _record(row) if row is not None else None


async def read_all(conn: "Connection") -> list[ReplicaRecord]:
    """Every replica's record."""
    return [_record(r) for r in (await conn.execute_core(select(*_COLUMNS))).fetchall()]


#: The parts of a replica's key, in its order, each with the column that holds it.
_PARTS = {
    "source": _t.source_id,
    "schema": _t.schema_name,
    "name": _t.table_name,
    "region": _t.for_region,
}


def _listed(parts: "Iterable[Sequence[str]]") -> tuple[Any, Any]:
    """The replicas a statement is of, however many, given each part of their keys as an array
    (PostgreSQL): the relation of them, each with its position, and which records are theirs. The
    statement's text is the same for any number of them, so it is compiled and prepared once."""
    listed = (
        func.unnest(
            *(
                bindparam(f"listed_{part}", list(of), type_=ARRAY(Text))
                for part, of in zip(_PARTS, parts, strict=True)
            )
        )
        .table_valued(*_PARTS, with_ordinality="at")
        .render_derived(name="listed")
    )
    return listed, and_(*(column == listed.c[part] for part, column in _PARTS.items()))


def _listed_rows(parts: "Iterable[Sequence[str]]") -> Any:
    """Every column of the record of each replica listed that has one, after its position."""
    listed, theirs = _listed(parts)
    return select(listed.c.at, *_COLUMNS).join_from(listed, replica_state, theirs)


def _parts(keys: "list[ReplicaKey]") -> "Iterable[Sequence[str]]":
    """Each part of ``keys``, as the store holds it."""
    return zip(*((*key[:3], _stored_region(key)) for key in keys), strict=True)


async def read_many(
    conn: "Connection", keys: "list[ReplicaKey]"
) -> dict[ReplicaKey, ReplicaRecord]:
    """The records of the replicas ``keys``, in one statement (REQ-2404: a worker's background
    re-read of the replicas it reads). A key with no row is not in the answer."""
    if not keys:
        return {}
    if conn.capabilities.dialect == "postgresql":
        found = await conn.execute_core(_listed_rows(_parts(keys)))
        return {(record := _record(r[1:])).key: record for r in found.fetchall()}
    rows = (await conn.execute_core(select(*_COLUMNS).where(_among(keys)))).fetchall()
    return {(record := _record(r)).key: record for r in rows}


def keys_of(named: "Iterable[Sequence[str]]") -> list[ReplicaKey]:
    """The keys the replica facts ``named``, which give each as a list of its parts."""
    return [cast(ReplicaKey, tuple(key)) for key in named]


async def changed(
    conn: "Connection", facts: "freshness.Table", listed: "freshness.Listed", *, read_at: float
) -> list[ReplicaKey]:
    """Which of the replicas ``listed`` have a record to read and publish in ``facts``: those whose
    row is not the one their entry was last published from (``freshness.Table.changed``). On a
    PostgreSQL control plane the rows are read in one statement and compared as PostgreSQL sent
    them, off the GIL, and nothing is built of one that has not changed. Another store's driver
    gives no such row: each record is read (:func:`read_many`)."""
    if conn.capabilities.dialect != "postgresql":
        return keys_of(listed.keys())
    from provisa.executor.drivers.postgresql import _prepare_raw_reader

    _prepare_raw_reader()  # psycopg's libpq, for the crate to read a result with; once a process
    rows = _listed_rows(listed.part(n) for n in range(len(_PARTS)))

    def compared(sc: Any) -> list[list[str]]:
        # No row is fetched: the cursor holds the whole result as PostgreSQL sent it.
        with sc.execute(rows) as result:
            return facts.changed(listed, result.cursor.pgresult, read_at=read_at)

    return keys_of(await conn.run_sync(compared))


class Failure(NamedTuple):
    """One recorded failure: how many in a row, and whether it repeats the one before."""

    attempts: int
    repeat: bool


@dataclass(frozen=True)
class RetryPolicy:
    """How long a failed build waits before it is tried again (REQ-1915): the operator's
    ``replication.retry_interval``, doubled for each failure in a row, never past
    ``replication.retry_interval_max``. Nothing stops the retries; a completed build puts the
    count of failures back to none, and with it the wait.

    Computed from ``failed_attempts`` and ``failed_at`` alone: there is no stored "next attempt"
    and no second clock, so a changed setting is in force for the very next decision."""

    interval: float
    ceiling: float

    def __post_init__(self) -> None:
        # The two settings are refused as a pair where they are saved and where they are loaded
        # (settings_registry.check_pairs); a policy is never made from one that slipped past.
        if self.ceiling < self.interval:
            raise ValueError(
                f"retry ceiling {self.ceiling:g} s is below the retry interval {self.interval:g} s"
            )

    def wait(self, failed_attempts: int) -> float:
        """Seconds after its last failure before a build that has failed ``failed_attempts``
        times in a row is tried again."""
        if self.interval <= 0:
            return 0.0
        wait = self.interval
        for _ in range(max(failed_attempts, 1) - 1):
            if wait >= self.ceiling:
                break
            wait = min(wait * 2, self.ceiling)
        return float(wait)

    def next_attempt_at(self, failed_at: datetime, failed_attempts: int) -> datetime:
        return failed_at + timedelta(seconds=self.wait(failed_attempts))

    def _due(self, now: datetime) -> Any:
        """The SQL for "this failed build's wait has passed": one comparison per step of the
        doubling, which the ceiling keeps few, and one for every count at or past the ceiling."""
        steps: list[Any] = []
        attempts = 1
        while self.wait(attempts) < self.wait(attempts + 1):
            # The first step also takes a record with no failure counted yet.
            counted = (
                _t.failed_attempts <= attempts if attempts == 1 else _t.failed_attempts == attempts
            )
            waited = _t.failed_at <= now - timedelta(seconds=self.wait(attempts))
            steps.append(and_(counted, waited))
            attempts += 1
        longest = _t.failed_at <= now - timedelta(seconds=self.wait(attempts))
        steps.append(longest if attempts == 1 else and_(_t.failed_attempts >= attempts, longest))
        return or_(*steps)


def retry_policy() -> RetryPolicy:
    """The policy in force: the two operator settings, read now (both are live)."""
    from provisa.core import settings_registry  # noqa: PLC0415 -- settings load the catalog

    return RetryPolicy(
        interval=float(settings_registry.value("replication.retry_interval")),
        ceiling=float(settings_registry.value("replication.retry_interval_max")),
    )


def _askable(retry: RetryPolicy | None, at: datetime) -> Any:
    """A record a build may be asked for at ``at``: not retired, and idle, or failed with its wait
    over (:func:`request_build`; no ``retry``: whatever the wait)."""
    retriable = _t.build_state == FAILED
    if retry is not None:
        retriable = and_(retriable, or_(_t.failed_at.is_(None), retry._due(at)))
    return and_(_t.retired_at.is_(None), or_(_t.build_state == IDLE, retriable))


async def request_refreshes(
    conn: "Connection", keys: "list[ReplicaKey]", *, retry: RetryPolicy
) -> int:
    """Ask for a build of each of the replicas ``keys`` that has a record, for the reads that were
    answered from its old copy (REQ-2404), in one statement: as :func:`request_build` asks for a
    read, :data:`REASON_READ`. How many requests this call made."""
    at = datetime.now(UTC)
    asked = (
        update(replica_state)
        .where(_askable(retry, at))
        .values(
            build_state=REQUESTED, requested_at=at, requested_reason=REASON_READ, waiting_on=None
        )
    )
    if conn.capabilities.dialect == "postgresql":
        asked = asked.where(_listed(_parts(keys))[1])
    else:
        asked = asked.where(_among(keys))
    return (await conn.execute_core(asked)).rowcount


async def request_build(
    conn: "Connection",
    key: ReplicaKey,
    reason: str,
    *,
    retry: RetryPolicy | None = None,
    model_stamp: int | None = None,
    now: datetime | None = None,
    unless_built: tuple[str, str] | None = None,
    only_if: Any = None,
) -> bool:
    """Ask for a build of the replica ``key``. True when this call made the request; False when
    a build was already requested or running (the caller has joined it), when
    ``retry`` holds it back, or when the replica is retired (the model no longer declares it:
    a retired replica is never rebuilt).

    ``model_stamp`` is the model stamp the asking process has loaded, recorded so that a node
    with an older model does not take the replica for one whose table is gone, and does not build
    it (:func:`_claimable`): the build is of the model it was asked for, or of a newer one. A build
    already requested under an older model is asked for under this one; the stamp never goes back.

    ``retry`` is given by a caller that must not ask again too soon after a failure — a read: a
    build whose wait (:class:`RetryPolicy`) has not passed is not requested again. A caller that
    gives none — an operator's own request — is tried at once, whatever the wait.

    ``unless_built`` is the store and definition hash a build of the caller's model would
    record: a replica recorded as built so is not asked for again. Convergence gives it: it
    decided from records it read before, and another process may have completed the build
    since (REQ-1915: two servers that see the declaration build the replica once).

    ``only_if`` is a further condition on the record as it stands when the request is made
    (:func:`request_for_read`)."""
    if reason not in REASONS:
        raise ValueError(f"unknown build reason {reason!r}; expected one of {REASONS}")
    at = now if now is not None else datetime.now(UTC)
    requested: dict[str, Any] = {
        "build_state": REQUESTED,
        "requested_at": at,
        "requested_reason": reason,
    }
    if model_stamp is not None:
        requested["model_stamp"] = _newest(model_stamp)
    askable = _askable(retry, at)
    if unless_built is not None:
        store, definition = unless_built
        askable = and_(
            askable,
            or_(
                _t.completed_at.is_(None),
                _t.built_store.is_distinct_from(store),
                _t.definition_hash.is_distinct_from(definition),
            ),
        )
    if only_if is not None:
        askable = and_(askable, only_if)
    result = await conn.execute_core(
        update(replica_state).where(_is(key), askable).values(**requested, waiting_on=None)
    )
    if (result.rowcount or 0) > 0:
        return True
    if model_stamp is not None:
        await conn.execute_core(
            update(replica_state)
            .where(_is(key), _t.retired_at.is_(None), _t.build_state == REQUESTED)
            .where(or_(_t.model_stamp.is_(None), _t.model_stamp < model_stamp))
            .values(model_stamp=model_stamp)
        )
    if reason in CHANGE_REASONS:
        # The rows changed while a build is running: the build may have read past the change.
        # The request is kept on the row, and :func:`record_completed` leaves the replica
        # requested (a request made after the build started) instead of idle.
        await conn.execute_core(
            update(replica_state)
            .where(_is(key), _t.retired_at.is_(None), _t.build_state == BUILDING)
            .values(requested_at=at, requested_reason=reason)
        )
    if (await conn.execute_core(select(_t.build_state).where(_is(key)))).fetchone() is not None:
        return False  # requested, building, failed too recently to ask again, or retired
    try:
        await conn.execute_core(
            replica_state.insert().values(
                source_id=key[0],
                schema_name=key[1],
                table_name=key[2],
                for_region=_stored_region(key),
                **{**requested, "model_stamp": model_stamp},
            )
        )
    except IntegrityError:
        return False  # another caller created the row in the same moment: its request stands
    return True


async def request_for_read(
    conn: "Connection",
    key: ReplicaKey,
    record: "ReplicaRecord | None",
    *,
    retry: RetryPolicy,
    model_stamp: int | None,
) -> bool:
    """Ask for the build a read needs, having judged ``record``, as :func:`request_build` does.
    Nothing is asked for when a build has completed since ``record`` was read: that build is the
    one the read needed, and one more would read the source again with nothing calling for it --
    on the ``signal`` change signal, bringing in a change no signal reported (REQ-1149). The
    caller reads the record again and judges the copy that landed."""
    judged = record.completed_at if record is not None else None
    return await request_build(
        conn,
        key,
        REASON_READ,
        retry=retry,
        model_stamp=model_stamp,
        # NULL: the copy was emptied since (:func:`unbuild`), so its build is still needed.
        only_if=or_(_t.completed_at.is_(None), _t.completed_at.is_not_distinct_from(judged)),
    )


def _newest(stamp: int) -> Any:
    """A record's model stamp once a process that has loaded ``stamp`` asks for or starts a build."""
    return case((_t.model_stamp > stamp, _t.model_stamp), else_=stamp)


def _of_model(loaded: ModelLoaded | None) -> Any:
    """The records a build under ``loaded`` may be made of: those asked for and last built under no
    newer model. A build under an older one would land what the asker already found wanting."""
    if loaded is None:
        return true()
    if loaded.stamp is None:
        return _t.model_stamp.is_(None)
    return or_(_t.model_stamp.is_(None), _t.model_stamp <= loaded.stamp)


def _built_under(loaded: ModelLoaded | None) -> dict[str, Any]:
    if loaded is None or loaded.stamp is None:
        return {}
    return {"model_stamp": _newest(loaded.stamp)}


def _claimable(now: datetime, retry: RetryPolicy, loaded: ModelLoaded | None) -> Any:
    """A record a runner may build: not retired, and requested; idle with a refresh due;
    building (whose builder may have died — only the runner that gets the replica's lock finds
    out); or failed and its wait has passed (:class:`RetryPolicy` — the runner tries a failed
    build again itself: a replica nobody reads would otherwise stay failed). THE one place the
    wait of a failed build is decided for a runner; a read's request asks the same policy."""
    due = and_(_t.build_state == IDLE, _t.next_refresh_at.is_not(None), _t.next_refresh_at <= now)
    again = and_(_t.build_state == FAILED, _t.failed_at.is_not(None), retry._due(now))
    return and_(
        _t.retired_at.is_(None),
        or_(_t.build_state.in_((REQUESTED, BUILDING)), due, again),
        _of_model(loaded),
    )


async def mark_awaited(conn: "Connection", keys: list[ReplicaKey], *, at: datetime) -> None:
    """A read waits on the coming builds of ``keys`` (REQ-2031): each requested or running one
    not already awaited is marked awaited at ``at``, so a runner takes it ahead of builds nobody
    waits on. The first wait's time stands, so awaited builds are taken oldest wait first."""
    for key in keys:
        await conn.execute_core(
            update(replica_state)
            .where(
                _is(key),
                _t.awaited_at.is_(None),
                _t.retired_at.is_(None),
                _t.build_state.in_((REQUESTED, BUILDING)),
            )
            .values(awaited_at=at)
        )


def _candidate_rows(
    now: datetime, limit: int, retry: RetryPolicy, loaded: ModelLoaded | None
) -> Any:
    """The claimable records (:func:`_claimable`): awaited first, oldest wait first; then the
    rest, oldest request first."""
    return (
        select(_t.source_id, _t.schema_name, _t.table_name, _t.for_region, _t.awaited_at)
        .where(_claimable(now, retry, loaded))
        .order_by(
            _t.awaited_at.asc().nulls_last(),
            _t.requested_at.asc().nulls_last(),
            _t.next_refresh_at.asc(),
        )
        .limit(limit)
    )


async def candidates(
    conn: "Connection",
    *,
    now: datetime,
    limit: int,
    retry: RetryPolicy,
    loaded: ModelLoaded | None = None,
) -> list[ReplicaKey]:
    """The replicas a runner may try to build (:func:`_claimable`): those a read waits on first,
    oldest wait first, then oldest request first. ``loaded``: the model it would build under
    (:func:`_of_model`); None from a caller that builds under none."""
    result = await conn.execute_core(_candidate_rows(now, limit, retry, loaded))
    return [_key_of(*r[:4]) for r in result.fetchall()]


async def awaited_first(
    conn: "Connection",
    *,
    now: datetime,
    limit: int,
    retry: RetryPolicy,
    loaded: ModelLoaded | None = None,
) -> tuple[list[ReplicaKey], list[ReplicaKey]]:
    """:func:`candidates` split in two: those a read waits on, oldest wait first, and the rest
    (REQ-2031)."""
    result = await conn.execute_core(_candidate_rows(now, limit, retry, loaded))
    awaited: list[ReplicaKey] = []
    rest: list[ReplicaKey] = []
    for row in result.fetchall():
        (awaited if row[4] is not None else rest).append(_key_of(*row[:4]))
    return awaited, rest


async def claim(
    conn: "Connection",
    key: ReplicaKey,
    *,
    holder: str,
    now: datetime,
    retry: RetryPolicy,
    loaded: ModelLoaded | None = None,
) -> bool:
    """Move the row to ``building`` for ``holder``. Called only by the process that holds the
    replica's lock; False when the row is no longer a candidate (another runner completed it
    between this runner's selection and its lock, the model stopped declaring it, or a newer model
    than ``loaded``, the one the build is made under, has asked for it since)."""
    result = await conn.execute_core(
        update(replica_state)
        .where(_is(key), _claimable(now, retry, loaded))
        .values(
            build_state=BUILDING,
            build_started_at=now,
            build_holder=holder,
            rows_copied=0,
            waiting_on=None,
            # What the copy it makes is of, for the processes that judge that copy.
            **_built_under(loaded),
        )
    )
    return (result.rowcount or 0) > 0


async def claim_sibling(
    conn: "Connection",
    key: ReplicaKey,
    *,
    holder: str,
    now: datetime,
    loaded: ModelLoaded | None = None,
) -> bool:
    """Move the row to ``building`` for ``holder`` because a build of another table of the
    same read is starting: the read gives this table's rows too, so it is built whatever its
    own state -- idle and not yet due, or failed and still waiting. Called only by the process
    that holds the replica's lock. False when the row is retired or gone, or asked for under a
    newer model than ``loaded``. Its failure record
    is left as it is: the build's completion clears it, and a failed read adds one attempt."""
    result = await conn.execute_core(
        update(replica_state)
        .where(_is(key), _t.retired_at.is_(None), _of_model(loaded))
        .values(
            build_state=BUILDING,
            build_started_at=now,
            build_holder=holder,
            rows_copied=0,
            waiting_on=None,
            # What the copy it makes is of, for the processes that judge that copy.
            **_built_under(loaded),
        )
    )
    return (result.rowcount or 0) > 0


async def record_started(
    conn: "Connection", key: ReplicaKey, *, method: str, load_kind: str
) -> None:
    """How the running build copies (its method, and whether the store takes a bulk stream or
    a row copy), written when the build starts so an operator sees it while it runs."""
    await conn.execute_core(
        update(replica_state)
        .where(_is(key), _t.build_state == BUILDING)
        .values(build_method=method, load_kind=load_kind)
    )


async def unclaim(conn: "Connection", key: ReplicaKey, *, waiting_on: str) -> None:
    """Put a claimed row back to ``requested`` because the build could not start, saying why."""
    await conn.execute_core(
        update(replica_state)
        .where(_is(key), _t.build_state == BUILDING)
        .values(build_state=REQUESTED, build_holder=None, waiting_on=waiting_on)
    )


async def defer(conn: "Connection", key: ReplicaKey, *, until: datetime, waiting_on: str) -> None:
    """Hold a requested or due build of ``key`` until ``until`` (REQ-1141: a load-protected
    table is refreshed only in its off-peak window): the record goes idle, due then, saying why.
    A build already running is left as it is."""
    await conn.execute_core(
        update(replica_state)
        .where(_is(key), _t.build_state.in_((REQUESTED, IDLE)))
        # A held build is no longer one a read can wait on: it is not taken first when due.
        .values(build_state=IDLE, next_refresh_at=until, waiting_on=waiting_on, awaited_at=None)
    )


async def set_waiting(conn: "Connection", keys: list[ReplicaKey], *, waiting_on: str) -> None:
    """Record why the requested builds ``keys`` were not started on this pass."""
    for key in keys:
        await conn.execute_core(
            update(replica_state)
            .where(_is(key), _t.build_state == REQUESTED)
            .values(waiting_on=waiting_on)
        )


async def record_feed(
    conn: "Connection", key: ReplicaKey, *, error: str | None, now: datetime
) -> None:
    """The state of the change-feed listener of the replica ``key``'s table (REQ-1861): down
    with the server's ``error`` (the time it went down is kept while it stays down), or watching
    (``error`` None). A replica with no record yet has none to show; convergence creates it."""
    values: dict[str, Any] = (
        {"feed_down_since": None, "feed_error": None}
        if error is None
        else {"feed_down_since": func.coalesce(_t.feed_down_since, now), "feed_error": error}
    )
    await conn.execute_core(update(replica_state).where(_is(key)).values(**values))


async def record_delta_applied(
    conn: "Connection", key: ReplicaKey, *, cursor: Any
) -> None:  # REQ-874
    """Record that a delta was applied: store the advanced cursor and clear ``delta_skipped``
    (this build was a delta, not a whole rebuild). ``cursor`` is max(cursor-field) over the
    applied rows (unchanged when the delta was empty); None when the build emptied the copy."""
    await conn.execute_core(
        update(replica_state)
        .where(_is(key))
        .values(delta_cursor=_stored_cursor(cursor), delta_skipped=None)
    )


def _stored_cursor(cursor: Any) -> str | None:
    """A delta cursor as the record holds it: NULL for none, so a copy emptied by its build is
    copied whole next (``delta.SKIP_FIRST_BUILD``) and no row below an old cursor is missed."""
    import json

    return None if cursor is None else json.dumps(cursor, default=str)


async def record_whole_rebuild(
    conn: "Connection", key: ReplicaKey, *, skipped: str, cursor: Any
) -> None:  # REQ-874
    """Record that this build was a whole rebuild, not a delta: ``skipped`` is the declared
    reason (``delta.SKIP_*``, shown on the status line), and ``cursor`` sets the delta cursor to
    the rebuilt data's max cursor-field so the next delta resumes from it. None, the source held
    no rows, clears it: the copy is empty, and the next build copies whole (REQ-926)."""
    await conn.execute_core(
        update(replica_state)
        .where(_is(key))
        .values(delta_skipped=skipped, delta_cursor=_stored_cursor(cursor))
    )


async def record_progress(conn: "Connection", key: ReplicaKey, *, rows_copied: int) -> None:
    """The running build's rows copied so far."""
    await conn.execute_core(
        update(replica_state)
        .where(_is(key), _t.build_state == BUILDING)
        .values(rows_copied=rows_copied)
    )


async def record_throttled(
    conn: "Connection", source_id: str, *, seconds: float, by: str, now: datetime | None = None
) -> None:
    """The running builds of ``source_id``'s tables are waiting ``seconds`` because ``by``
    (the source's service) is throttling the read, or are no longer waiting (``seconds`` 0).
    One read feeds every table of the source it is building, so each says the same."""
    at = now if now is not None else datetime.now(UTC)
    wait = (
        {"by": by, "seconds": seconds, "until": (at + timedelta(seconds=seconds)).isoformat()}
        if seconds > 0
        else None
    )
    await conn.execute_core(
        update(replica_state)
        .where(_t.source_id == source_id, _t.build_state == BUILDING)
        .values(build_wait=wait)
    )


async def record_parts(
    conn: "Connection",
    key: ReplicaKey,
    *,
    done: int,
    total: int,
    unit: str,
    first: bool,
    wrote: bool,
) -> None:
    """How far a running build that lands a part at a time has got: ``done`` of ``total``
    ``unit`` (mailboxes). ``first`` says the replica had no copy before this build, so what it
    holds until the build ends is only the parts landed so far. ``wrote`` says the build is
    about to write, or has written, to the replica in place: recorded before its first write,
    and kept until a build completes (:attr:`ReplicaRecord.written_in_place`)."""
    await conn.execute_core(
        update(replica_state)
        .where(_is(key), _t.build_state == BUILDING)
        .values(
            build_progress={
                "done": done,
                "total": total,
                "unit": unit,
                "first": first,
                "wrote": wrote,
            }
        )
    )


async def record_partial(
    conn: "Connection",
    key: ReplicaKey,
    *,
    store: str,
    now: datetime,
    definition_hash: str | None,
    built_columns: list | None,
    kept_for_good: bool,
) -> bool:
    """The first part of a replica that had no copy in ``store`` has landed: there is now a
    replica to read there, and its build goes on. Reads move onto it as they do at a
    completion (``mark_first_completion``), in the same transaction. True when this made the
    replica readable; False when it already was, or the build is no longer running."""
    async with conn.transaction():
        found = await conn.execute_core(
            select(_t.build_state, _t.completed_at, _t.built_store).where(_is(key))
        )
        row = found.fetchone()
        if row is None or row[0] != BUILDING or (row[1] is not None and row[2] == store):
            return False
        # Before the copy is recorded, as at a completion: the stamp says "a replica that was
        # not there to read now is".
        await mark_first_completion(conn, key, store, kept_for_good=kept_for_good)
        await conn.execute_core(
            update(replica_state)
            .where(_is(key), _t.build_state == BUILDING)
            .values(
                completed_at=now,
                verified_at=None,
                source_token=None,
                built_store=store,
                definition_hash=definition_hash,
                built_columns=built_columns,
            )
        )
        return True


async def record_verified(conn: "Connection", key: ReplicaKey, *, now: datetime) -> bool:
    """The table's probe found its source unchanged since the copy was built (REQ-855): the
    copy is current as of ``now``. True when there is a copy to say so of; a table never built,
    or retired, is not verified."""
    result = await conn.execute_core(
        update(replica_state)
        .where(_is(key), _t.completed_at.is_not(None), _t.retired_at.is_(None))
        .values(verified_at=now)
    )
    return (result.rowcount or 0) > 0


#: The builds of one replica the build log keeps: its last ones, pruned as each is written. A
#: count, not an age, so a replica built every minute and one built monthly both keep a history
#: of their own, and the log's size is bounded by the replicas there are.
REPLICA_BUILD_LOG_KEEP = 200

_log_t = replica_build_log.c


def _logged(key: ReplicaKey) -> Any:
    """The build log's rows of the replica ``key``."""
    return and_(
        _log_t.source_id == key[0],
        _log_t.schema_name == key[1],
        _log_t.table_name == key[2],
        _log_t.for_region == _stored_region(key),
    )


async def _log_build(
    conn: "Connection",
    key: ReplicaKey,
    *,
    outcome: str,
    now: datetime,
    method: str | None = None,
    rows_copied: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    """Append the build of ``key`` that ended at ``now`` to the build log, with when it started
    (its record's ``build_started_at``, read before the record is written), and drop what is past
    the replica's last REPLICA_BUILD_LOG_KEEP."""
    started = (
        await conn.execute_core(select(_t.build_started_at).where(_is(key)))
    ).scalar_one_or_none()
    await conn.execute_core(
        insert(replica_build_log).values(
            source_id=key[0],
            schema_name=key[1],
            table_name=key[2],
            for_region=_stored_region(key),
            started_at=started,
            finished_at=now,
            outcome=outcome,
            method=method,
            rows_copied=rows_copied,
            error_code=error_code,
            error_message=error_message,
        )
    )
    mine = _logged(key)
    kept = select(_log_t.id).where(mine).order_by(_log_t.id.desc()).limit(REPLICA_BUILD_LOG_KEEP)
    await conn.execute_core(delete(replica_build_log).where(mine, _log_t.id.not_in(kept)))


async def record_completed(
    conn: "Connection",
    key: ReplicaKey,
    *,
    rows_copied: int,
    method: str,
    content_hash: str | None,
    store: str,
    next_refresh_at: datetime | None,
    now: datetime,
    definition_hash: str | None = None,
    built_columns: list | None = None,
    notes: "tuple[BuildNote, ...]" = (),
    source_token: str | None = None,
    kept_for_good: bool,
) -> None:
    """The build finished and its table was swapped in, in the store ``store`` identifies.
    ``definition_hash`` and ``built_columns`` say what it was built from and which columns it
    has (None from a caller that does not track them: the next convergence asks again).
    ``note`` is what the build had to say of its copy; a build with nothing to say clears the
    note the one before it left. ``source_token`` is what the source's probe answered before the
    build read it (REQ-855); None from a build that asked none, which clears the one before.

    When this is the first replica in this store of a promoted table, or of one kept for good
    (``kept_for_good``: its cache_ttl never expires, REQ-2031), the replica-state stamp
    advances with the completion (REQ-826, ``mark_first_completion``): the completion and the
    stamp are one transaction, so no process is told of a replica that was not recorded.

    A build that kept the copy because its source answered no rows (its notes carry
    :data:`SOURCE_ANSWERED_NO_ROWS`, REQ-926) leaves what the copy was built from as it was: its
    content hash, definition, columns, probe token, store, method and counts still describe
    the copy that stands, and the next build compares with them."""
    kept = any(note.code == SOURCE_ANSWERED_NO_ROWS for note in notes)
    built: dict[str, Any] = (
        {}
        if kept
        else {
            "source_token": source_token,
            "content_hash": content_hash,
            "built_store": store,
            "definition_hash": definition_hash,
            "built_columns": built_columns,
            "build_method": method,
            "rows_copied": rows_copied,
        }
    )
    # A delta copies the changes only: its count says nothing of the table's size, so the last
    # whole build's count stands; nor does a build that kept the copy it had.
    if not kept and method != DELTA_METHOD:
        built["completed_rows"] = rows_copied
    async with conn.transaction():
        await mark_first_completion(conn, key, store, kept_for_good=kept_for_good)
        await _log_build(
            conn, key, outcome="completed", now=now, method=method, rows_copied=rows_copied
        )
        await conn.execute_core(
            update(replica_state)
            .where(_is(key))
            .values(
                # A change reported after this build started (request_build) is not in it for
                # certain: the replica is served as built and is requested again.
                build_state=case(
                    (
                        and_(
                            _t.requested_reason.in_(CHANGE_REASONS),
                            _t.requested_at.is_not(None),
                            _t.build_started_at.is_not(None),
                            _t.requested_at > _t.build_started_at,
                        ),
                        REQUESTED,
                    ),
                    else_=IDLE,
                ),
                build_holder=None,
                **built,
                completed_at=now,
                verified_at=None,
                next_refresh_at=next_refresh_at,
                last_error=None,
                last_error_code=None,
                last_error_params=None,
                build_notes=[{"code": note.code, "params": note.params} for note in notes],
                build_wait=None,
                build_progress=None,
                failed_at=None,
                failed_attempts=0,
                waiting_on=None,
                awaited_at=None,
            )
        )


async def record_failed(
    conn: "Connection",
    key: ReplicaKey,
    *,
    error: str,
    now: datetime,
    code: str | None = None,
    params: dict | None = None,
) -> "Failure":
    """The build failed. The previous replica, if any, is untouched and stays readable.
    ``code`` and ``params`` name a cause Provisa knows (``replica_errors``). The count of
    failures in a row goes up by one; a completed build puts it back to none.

    Returns the count of failures in a row including this one, and whether this failure repeats
    the one before it (the same error text, in an unbroken run of failures) — what the runner's
    log needs to say a repeat in one line."""
    before = (
        await conn.execute_core(
            select(_t.build_state, _t.failed_attempts, _t.last_error).where(_is(key))
        )
    ).fetchone()
    earlier = int(before[1] or 0) if before is not None else 0
    repeat = earlier > 0 and before is not None and before[2] == error
    # The log row and the record are one write: the log says what the record says.
    async with conn.transaction():
        await _log_build(conn, key, outcome="failed", now=now, error_code=code, error_message=error)
        await conn.execute_core(
            update(replica_state)
            .where(_is(key))
            .values(
                build_state=FAILED,
                build_holder=None,
                build_wait=None,
                last_error=error,
                last_error_code=code,
                last_error_params=params,
                failed_at=now,
                failed_attempts=_t.failed_attempts + 1,
                awaited_at=None,
            )
        )
    return Failure(attempts=earlier + 1, repeat=repeat)


# -- retiring a replica the model no longer declares (REQ-1915, REQ-1919) ----------------------


async def retire(conn: "Connection", key: ReplicaKey, *, now: datetime) -> bool:
    """Mark the replica ``key`` retired: the model no longer declares it. Nothing is dropped;
    the record is no longer built or refreshed. True when this call retired it."""
    result = await conn.execute_core(
        update(replica_state).where(_is(key), _t.retired_at.is_(None)).values(retired_at=now)
    )
    return (result.rowcount or 0) > 0


async def unretire(conn: "Connection", key: ReplicaKey) -> bool:
    """The model declares the replica ``key`` again before it was dropped: it keeps its table."""
    result = await conn.execute_core(
        update(replica_state).where(_is(key), _t.retired_at.is_not(None)).values(retired_at=None)
    )
    return (result.rowcount or 0) > 0


async def unbuild_retired(conn: "Connection", key: ReplicaKey) -> bool:
    """Mark the retired replica ``key`` as holding no replica, before its table is dropped: a
    declaration that comes while the drop runs finds nothing built and asks for a build. False
    when the model declared it again first, which keeps its table."""
    result = await conn.execute_core(
        update(replica_state).where(_is(key), _t.retired_at.is_not(None)).values(completed_at=None)
    )
    return (result.rowcount or 0) > 0


async def unbuild(conn: "Connection", key: ReplicaKey) -> bool:
    """Mark the replica ``key`` as holding no replica: its table was emptied (a reconcile
    re-created it to a changed shape), so its record must stop calling it built. Without this its
    record kept the rows and content hash of a build whose rows were dropped, a read refused it as
    landed elsewhere, and the next build, finding the same content, kept the empty table."""
    result = await conn.execute_core(
        update(replica_state).where(_is(key)).values(completed_at=None, content_hash=None)
    )
    return (result.rowcount or 0) > 0


async def distrust(conn: "Connection", key: ReplicaKey, *, now: datetime) -> None:
    """The source of the replica ``key`` changed connection as the replica was built: the rows it
    holds are of where the source was, whichever of its settings changed (REQ-1914). What it was
    built from is forgotten, but for the rows its landing filter left out
    (``replica_converge.forget_built_from``), so the next build copies the table whole and swaps it
    in whatever it reads: no delta from the cursor kept, no "unchanged" by the hash kept. That build
    is asked for here, and the failure recorded after this (:func:`record_failed`) does not drop it: a runner
    makes it once the wait has passed, and the convergence of the model read with the change,
    finding no place recorded, at once. Until then the replica stays readable, as that of a
    source moved between two builds does."""
    from provisa.federation.replica_converge import forget_built_from

    built_from = (
        await conn.execute_core(select(_t.definition_hash).where(_is(key)))
    ).scalar_one_or_none()
    await conn.execute_core(
        update(replica_state)
        .where(_is(key))
        .values(
            definition_hash=forget_built_from(built_from),
            content_hash=None,
            delta_cursor=None,
            requested_at=now,
            requested_reason=REASON_DEFINITION,
        )
    )


async def retired_before(conn: "Connection", before: datetime) -> list[ReplicaKey]:
    """The replicas retired at or before ``before``: those whose wait is over."""
    result = await conn.execute_core(
        select(_t.source_id, _t.schema_name, _t.table_name, _t.for_region).where(
            _t.retired_at.is_not(None), _t.retired_at <= before
        )
    )
    return [_key_of(*r) for r in result.fetchall()]


async def forget(conn: "Connection", key: ReplicaKey) -> bool:
    """Remove the record of a retired replica whose table has been dropped. Only a record that
    is still retired goes: one the model declared again in the meantime stays."""
    result = await conn.execute_core(
        replica_state.delete().where(_is(key), _t.retired_at.is_not(None))
    )
    forgotten = (result.rowcount or 0) > 0
    if forgotten:  # its builds go with it
        await conn.execute_core(delete(replica_build_log).where(_logged(key)))
    return forgotten


# -- REQ-2015: the indexes of the standing replica or materialized view ---------------------

#: The first part of a materialized view's key among the objects that carry indexes: no source's
#: id, so a view's lock and record are never a replica's.
VIEW_INDEXES = "__view_indexes__"


def view_index_key(mv_id: str) -> ReplicaKey:
    """The key a materialized view's indexes go by: on its build row, under its index lock."""
    return (VIEW_INDEXES, "", mv_id)


def _index_row(key: ReplicaKey) -> tuple[Any, Any]:
    """The table that holds ``key``'s index state and the row of it: a view's on its build row
    (``mv_build_state``), a replica's on its own."""
    if key[0] == VIEW_INDEXES:
        return mv_build_state, mv_build_state.c.mv_id == key[2]
    return replica_state, _is(key)


def _spec(rec: dict[str, Any]) -> Any:
    from provisa.federation.replica_indexes import IndexSpec

    return IndexSpec.from_record(rec)


def _landing(landed_at: datetime) -> str:
    return landed_at.isoformat()


async def record_index_plan(
    conn: "Connection", key: ReplicaKey, landed_at: datetime, specs: list[Any]
) -> None:
    """REQ-2015: the landing completed at ``landed_at`` asks for ``specs`` (its indexes,
    ``replica_indexes.IndexSpec``). Whatever an earlier landing
    asked for, built or failed is replaced: those indexes were on the table this landing
    replaced."""
    state = (
        {
            "for": _landing(landed_at),
            "wanted": [s.as_record() for s in specs],
            "built": [],
            "failed": {},
        }
        if specs
        else None
    )
    async with conn.transaction():
        await conn.execute_core(
            update(replica_state)
            .where(_is(key), _t.completed_at == landed_at)
            .values(index_state=state)
        )
        await config_stamp.advance(conn, config_stamp.INDEXES)


async def record_view_index_plan(
    conn: "Connection",
    mv_id: str,
    landed_at: datetime,
    specs: list[Any],
    table: tuple[str, str],
) -> None:
    """REQ-2015: the landing of the view ``mv_id`` at ``landed_at`` asks for ``specs`` on its
    stored ``table`` (schema, table). A landing replaces what the one before it asked for, as a
    replica's does: the build row holds the view's standing landing alone. A view is refreshed in
    place, so a build row has no landing of its own for a plan to name."""
    state = (
        {
            "for": _landing(landed_at),
            "table": list(table),
            "wanted": [s.as_record() for s in specs],
            "built": [],
            "failed": {},
        }
        if specs
        else None
    )
    async with conn.transaction():
        await conn.execute_core(
            update(mv_build_state).where(mv_build_state.c.mv_id == mv_id).values(index_state=state)
        )
        await config_stamp.advance(conn, config_stamp.INDEXES)


@dataclass(frozen=True)
class DueIndexes:
    key: ReplicaKey
    landed_at: str
    specs: tuple[Any, ...]
    #: A view's stored (schema, table); None for a replica, whose address its model row gives.
    address: tuple[str, str] | None = None


def _left(state: dict[str, Any]) -> tuple[Any, ...]:
    settled = set(state["built"]) | set(state["failed"])
    return tuple(_spec(s) for s in state["wanted"] if s["name"] not in settled)


async def due_indexes(conn: "Connection", store: "Callable[[], str]") -> list[DueIndexes]:
    """Each replica in the store ``store`` identifies (``replica_builds.store_identity``), and
    each view, whose standing landing asked for an index that is neither built nor failed. A
    replica built in another store is that store's to index: there is no such table in this one,
    and the failure recorded for it would keep the store that has it from building the index."""
    rows = (
        await conn.execute_core(
            select(
                _t.source_id,
                _t.schema_name,
                _t.table_name,
                _t.for_region,
                _t.index_state,
                _t.built_store,
            ).where(
                _t.index_state.is_not(None),
                _t.retired_at.is_(None),
                _t.completed_at.is_not(None),
            )
        )
    ).fetchall()
    unbuilt = [(row, left) for row in rows if (left := _left(row.index_state))]
    # Asked only when a replica has an index left to build: a deployment may have no store.
    here = store() if unbuilt else None
    out: list[DueIndexes] = []
    for row, left in unbuilt:
        if row.built_store == here:
            key = _key_of(row.source_id, row.schema_name, row.table_name, row.for_region)
            out.append(DueIndexes(key, row.index_state["for"], left))
    views = (
        await conn.execute_core(
            select(mv_build_state.c.mv_id, mv_build_state.c.index_state).where(
                mv_build_state.c.index_state.is_not(None)
            )
        )
    ).fetchall()
    for row in views:
        left = _left(row.index_state)
        if left:
            schema, table = row.index_state["table"]
            out.append(
                DueIndexes(view_index_key(row.mv_id), row.index_state["for"], left, (schema, table))
            )
    return out


def _built(state: dict[str, Any] | None) -> "TableIndexes | tuple[tuple[str, ...], ...]":
    """Each index ``state`` records as built: with the types its columns are looked up by and those
    of the copy's columns, once a build has recorded them; by its columns' names until then."""
    if state is None:
        return ()
    built = tuple(tuple(s["columns"]) for s in state["wanted"] if s["name"] in state["built"])
    if "told" not in state:
        return built
    from provisa.core.source_indexes import TableIndexes

    return TableIndexes.from_record(state["told"]).of_columns(built)


async def copies_indexes(
    conn: "Connection", state: Any
) -> "dict[tuple[str, str], TableIndexes | tuple[tuple[str, ...], ...]]":
    """REQ-2404: each index built on each standing copy of ``state``'s engine, by
    the copy's (schema, table) in its store: a replica's, and a materialized view's once it has
    asked for any. A copy whose indexes are still to build has none."""
    backend = state.federation_engine.engine.backend
    found: dict[tuple[str, str], TableIndexes | tuple[tuple[str, ...], ...]] = {}
    replicas = await conn.execute_core(
        select(_t.source_id, _t.schema_name, _t.table_name, _t.for_region, _t.index_state).where(
            _t.completed_at.is_not(None), _t.retired_at.is_(None)
        )
    )
    for row in replicas.fetchall():
        key = _key_of(row.source_id, row.schema_name, row.table_name, row.for_region)
        address = backend.replica_address(
            state,
            source_id=row.source_id,
            schema_name=row.schema_name,
            table_name=row.table_name,
            for_region=calling_region(key),
        )
        found[(address.schema, address.table)] = _built(row.index_state)
    views = await conn.execute_core(
        select(mv_build_state.c.index_state).where(mv_build_state.c.index_state.is_not(None))
    )
    for row in views.fetchall():
        schema, table = row.index_state["table"]
        found[(schema, table)] = _built(row.index_state)
    return found


async def settle_index_state(
    conn: "Connection", key: ReplicaKey, landed_at: str, change: "Callable[[dict], None]"
) -> bool:
    """Apply ``change`` to ``key``'s index state if it still belongs to the landing
    ``landed_at``. False: a later landing replaced the table, and this index belonged to the
    one before it."""
    table, row = _index_row(key)
    async with conn.transaction():
        state = (
            await conn.execute_core(select(table.c.index_state).where(row).with_for_update())
        ).scalar_one_or_none()
        if state is None or state["for"] != landed_at:
            return False
        change(state)
        await conn.execute_core(update(table).where(row).values(index_state=state))
        await config_stamp.advance(conn, config_stamp.INDEXES)
    return True


async def index_state_current(conn: "Connection", key: ReplicaKey, landed_at: str) -> bool:
    """Whether ``key``'s index state still belongs to the landing ``landed_at``."""
    table, row = _index_row(key)
    state = (await conn.execute_core(select(table.c.index_state).where(row))).scalar_one_or_none()
    return state is not None and state["for"] == landed_at


# --- a demo sandbox's copy of its template's replicas (REQ-2006) ------------------------------


async def completed_rows(conn: "Connection") -> list[dict]:
    """Every replica record that has a completed build, whole: what a demo sandbox copies from
    its template along with the replicas themselves."""
    rows = (
        await conn.execute_core(select(replica_state).where(_t.completed_at.is_not(None)))
    ).fetchall()
    return [dict(r._mapping) for r in rows]


async def record_copied(conn: "Connection", rows: list[dict]) -> None:
    """Record replicas copied into this store from another org's (a demo sandbox's, from its
    template): each completed as the row says, idle, with no build of this org's own behind it."""
    if rows:
        await conn.execute_core_many(insert(replica_state), rows)


async def progress(conn: "Connection") -> tuple[int, list[str]]:
    """How many live replicas have a completed build, and the tables whose last build failed and
    left none (a demo template's readiness, REQ-2006)."""
    rows = (
        await conn.execute_core(
            select(_t.table_name, _t.build_state, _t.completed_at).where(_t.retired_at.is_(None))
        )
    ).fetchall()
    landed = sum(1 for r in rows if r[2] is not None)
    failed = [r[0] for r in rows if r[1] == FAILED and r[2] is None]
    return landed, failed


async def record_adopted(conn: "Connection", rows: list[dict]) -> None:
    """Record replicas adopted into this store from a seed (a demo template's, REQ-2006), over
    whatever was recorded of them before: each is completed as the row says, idle."""
    async with conn.transaction():
        for row in rows:
            await conn.execute_core(delete(replica_state).where(_is(_row_key(row))))
        if rows:
            await conn.execute_core_many(insert(replica_state), rows)
