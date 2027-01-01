# Copyright (c) 2026 Kenneth Stott
# Canary: dfb8dec5-e07e-44a0-a0ba-d5b46e83774b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Replicas converge to the declared model (REQ-1915, REQ-1919, REQ-1920).

Nothing calls "build this replica" when a table is saved, and nothing calls "delete this
replica" when one is removed. The model says which tables are served from a whole-table replica
on this engine; the state store says which replicas there are. :func:`converge_replicas`
compares the two, in every process that does background work, each time that process builds
its model (at boot, after its own change, and when another worker's change reaches it through
the model stamp, REQ-1914):

- a table that should have a replica and has no completed build in this store, or whose copy
  cannot answer the model or was read from where its source no longer is, has a build requested
  (:func:`needs_build`); a change the copy still answers leaves it standing;
- a replica the state store records whose table is no longer declared (table or source
  deleted, setting changed to Never, demoted) is RETIRED — marked, nothing dropped — and
  dropped by a later pass once every node has had time to reload its model and every statement
  already addressed at it has ended (:func:`drop_retired`, run by the build runner's pass).
  A table declared again before the drop is un-retired and keeps its replica.

So an admin save, a config-file load, an environment copy, a delete, a demotion and a boot are
one code path, on whichever node made the change or none of them, and the model store knows
nothing of replication.

What makes it safe with many nodes running it at once:

- it reads the state store once and the model from memory, and every write it makes is
  conditional, so running it twice changes nothing the second time;
- it only ever drops what the state store records, at the address the resolver gives; a table
  in the replicas schema with no record is never touched;
- a node retires a record only when the model it has loaded is at least as new as the one the
  record was requested at, so a node that has not yet seen a new table cannot take its replica
  for one whose table is gone; nor does it ask for a build of one: two models would build it over
  each other;
- a build and a drop of one replica are exclusive (the replica's lock).
"""

# Requirements: REQ-1915, REQ-1919, REQ-1920

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from provisa.core.org_ids import runs_jobs_of
from provisa.core.runtime_gone import RuntimeNotBuilt, left_to_the_next_runtime
from provisa.federation import replica_state
from provisa.federation.replica_state import ReplicaKey

if TYPE_CHECKING:
    from provisa.federation.residency import LandingArgs

log = logging.getLogger(__name__)

#: The columns of a source that are its place: a change of any moves the table elsewhere
#: (REQ-1914). What a read of the source reaches, and as whom (``source_version.READS_FROM``), of
#: what a source holds; never a credential itself (the secrets it names are :func:`_credential`).
_SOURCE_IDENTITY = (
    "type",
    "host",
    "port",
    "database",
    "username",
    "path",
    "base_url",
    "download_from",
    "use_pgbouncer",
    "pgbouncer_port",
)


#: The columns of a source that may name the credential it is read with: its password, and in its
#: mapping or hints a token, an auth block or a code source's secrets (``mapping.auth``,
#: ``mapping.secrets``).
_CREDENTIAL_HOLDERS = ("password", "mapping", "federation_hints")

#: A reference to a secret as an operator writes one (``${secret:NAME}``, ``${env:NAME}``):
#: ``core.secrets``' own pattern.
_REFERENCE = re.compile(r"\$\{\w+:[^}]+\}")


def _references(value: Any, at: str, found: dict[str, list[str]]) -> None:
    """Into ``found``, by where it stands under ``at``, each secret reference ``value`` holds."""
    if isinstance(value, dict):
        for name in sorted(value, key=str):
            _references(value[name], f"{at}.{name}", found)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _references(item, f"{at}[{index}]", found)
    elif is_dataclass(value) and not isinstance(value, type):
        # A log a source holds, as its table reads it (``logs.held.Held``): its own login.
        for part in fields(value):
            _references(getattr(value, part.name), f"{at}.{part.name}", found)
    elif isinstance(value, str) and (named := _REFERENCE.findall(value)):
        found[at] = named


def _credential(source: Any) -> dict[str, list[str]]:
    """Where ``source`` names a secret it is read with, and which: the references alone, never a
    value (REQ-1914). Pointed at another account by another reference, its copy is of another
    account's rows. A value written in place of a reference is no part of it, as the value a
    reference resolves to is not: a secret rotated under one name moves nothing."""
    found: dict[str, list[str]] = {}
    for name in _CREDENTIAL_HOLDERS:
        _references(getattr(source, name, None), name, found)
    return found


def _place(source: Any) -> str:
    """A digest of ``source``'s place (:data:`_SOURCE_IDENTITY`), of the secrets it is read with
    (:func:`_credential`) and, for one called through an ``api_sources`` row, of that row's base
    URL and credential (``Source.api_place``, REQ-1895)."""
    identity = {name: _plain(getattr(source, name, None)) for name in _SOURCE_IDENTITY}
    credential = _credential(source)
    if credential:  # a source naming no secret keeps the digest it always had
        identity["credential"] = credential
    api_place = getattr(source, "api_place", None)
    if api_place is not None:  # a source with no API row keeps the digest it always had
        identity["api"] = api_place
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


#: Ends the place of a definition whose build reads the commit time of its rows (REQ-1163).
_COMMITS = "+commits"


def _place_of(definition: str | None) -> str | None:
    if definition is None or ":" not in definition:
        return None
    return definition.split(":", 1)[0]


def built_at_place(definition: str | None) -> str | None:
    """The place of the source a replica of digest ``definition`` (:func:`definition_hash`) was
    built from; None for one recorded before its place was."""
    place = _place_of(definition)
    return None if place is None else place.removesuffix(_COMMITS)


def _reads_commits(definition: str | None) -> bool:
    return (_place_of(definition) or "").endswith(_COMMITS)


def filter_digest(landing_filter: str | None) -> str | None:
    """What a definition says of the landing filter (REQ-2062) its rows were kept by; None: every
    row of the table was landed."""
    if landing_filter is None:
        return None
    from provisa.core.landing_filter import normal

    return hashlib.sha256(normal(landing_filter).encode()).hexdigest()


def built_filter(definition: str | None) -> str | None:
    """The :func:`filter_digest` a replica of digest ``definition`` was landed under."""
    parts = (definition or "").split(":")
    return parts[2] if len(parts) > 2 else None


def forget_built_from(definition: str | None) -> str | None:
    """``definition`` with everything but its landing filter forgotten: what a copy whose source
    changed as it was read is recorded built from. Which rows it lacks is still known."""
    kept = built_filter(definition)
    return None if kept is None else f"::{kept}"


def carried_definition(recorded: str | None, was: str, now: str) -> str | None:
    """What a copy recorded as built from ``recorded`` is recorded built from once it is carried to
    where the model that gave it ``was`` gives it ``now``: ``now``, when it was built from that very
    model. One the model has changed under since keeps what it was built from, read at the place
    ``now`` names, so its next refresh still finds it changed and copies it whole."""
    if recorded == was:
        return now
    if recorded is None or ":" not in recorded:
        return recorded  # what it was built from is not known, there or here
    place = built_at_place(now) or ""
    rest = recorded.split(":", 1)[1]
    return f"{place + _COMMITS if _reads_commits(recorded) else place}:{rest}"


def definition_hash(
    source: Any,
    address: Any,
    columns: list[tuple[str, str]],
    pk_columns: list[str],
    *,
    landing_filter: str | None,
) -> str:
    """What a replica is built from, as a digest: the address it is written at, its columns in
    order with their types, its key, its source's place and, where it has one, its landing filter
    (REQ-2062). A model that gives a different digest than the last build recorded asks for a
    new copy when the copy there is cannot answer it (:func:`needs_build`). It leads with the digest
    of the place alone (:func:`built_at_place`), so a move is told from any other change
    (REQ-1914), and ends with that of the landing filter alone (:func:`built_filter`), where there
    is one, so a copy that holds other rows is too."""
    place = _place(source)
    from provisa.federation.commit_time import SOURCE_COMMITTED_AT, reads_commit_time

    # REQ-1163: a table carrying its commit time is built anew when its source starts keeping
    # commit timestamps -- the column fills.
    commit_time = (
        {"commit_time": reads_commit_time(source)}
        if any(name == SOURCE_COMMITTED_AT for name, _type in columns)
        else {}
    )
    described = {
        "address": [address.schema, address.table],
        "columns": [[name, ir_type] for name, ir_type in columns],
        "key": list(pk_columns),
        "source": place,
        # Only where it is set: a table without one keeps the digest it always had.
        **({"landing_filter": landing_filter} if landing_filter is not None else {}),
        **commit_time,
    }
    parts = [
        place + _COMMITS if commit_time.get("commit_time") else place,
        hashlib.sha256(json.dumps(described, sort_keys=True).encode()).hexdigest(),
    ]
    kept_by = filter_digest(landing_filter)
    if kept_by is not None:
        parts.append(kept_by)
    return ":".join(parts)


def replica_definition(source: Any, address: Any, args: LandingArgs) -> str:
    """The definition a whole-table replica of ``args`` (``residency.resolve_landing_args``) at
    ``address`` is recorded built from, ``source`` as ``registry_view.placed_sources`` gives it:
    the build's record, and what a demo template's export compares it with before moving it to
    its source's new address (``demo_addresses``)."""
    return definition_hash(
        source, address, args.columns, args.pk_columns, landing_filter=args.landing_filter
    )


def same_place(was: Any, now: Any) -> bool:
    """Whether a source as it was and as it is are at one place (:func:`_place`)."""
    return _place(was) == _place(now)


def _plain(value: Any) -> Any:
    return getattr(value, "value", value)  # an enum's value, anything else as it is


def still_answers(
    built_from: str | None,
    built_columns: list | None,
    columns: list[tuple[str, str]],
    kept_by: str | None,
) -> bool:
    """Whether a replica recorded as built from the definition ``built_from`` with
    ``built_columns`` can answer anything the model can now ask of a table declaring ``columns``
    and the landing filter of digest ``kept_by`` (:func:`filter_digest`): it was landed under that
    filter, so it holds the rows the table now has, and it has the columns
    (:func:`has_columns`). A column removed from the model, a changed key or a moved source leave
    the old rows usable."""
    return built_filter(built_from) == kept_by and has_columns(built_columns, columns)


def has_columns(built_columns: list | None, columns: list[tuple[str, str]]) -> bool:
    """Whether every one of ``columns`` is among ``built_columns`` with the same type: a column
    added or retyped is not."""
    if built_columns is None:
        return False
    have = {(name, ir_type) for name, ir_type in built_columns}
    return all((name, ir_type) in have for name, ir_type in columns)


def needs_build(
    built_from: str | None,
    built_columns: list | None,
    wanted: str,
    columns: list[tuple[str, str]],
) -> bool:
    """Whether a copy standing in its engine's store, recorded as built from the definition
    ``built_from`` with ``built_columns``, is to be built again for the model that gives it the
    definition ``wanted`` and ``columns``: when it cannot answer that model
    (:func:`still_answers`), when its source has moved (REQ-1914), or when its source has begun to
    keep the commit times its rows lack (REQ-1163; one that stops takes none from the copy). Any
    other change leaves the copy as it stands, whether it expires or not: the next refresh of one
    that does lands it as the model then declares it."""
    return (
        built_at_place(built_from) != built_at_place(wanted)
        or (_reads_commits(wanted) and not _reads_commits(built_from))
        or not still_answers(built_from, built_columns, columns, built_filter(wanted))
    )


def behind(record: replica_state.ReplicaRecord, stamp: int | None) -> bool:
    """Whether ``record`` was asked for or built under a newer model than the one loaded at
    ``stamp``: that model decides about it, not this one."""
    return record.model_stamp is not None and (stamp is None or stamp < record.model_stamp)


def _field(holder: Any, name: str) -> Any:
    return holder[name] if isinstance(holder, dict) else getattr(holder, name)


def whole_copy(source: Any, table: Any, engine: Any) -> bool:
    """Whether the replica of ``table`` is a whole copy of it, the kind a build makes. Three
    kinds of table are served from the store and never built whole:

    - one whose source is a PUSH type (REQ-1907/REQ-929: ingest, websocket, kafka): its rows are
      fed by its push path (a listener, or the ingest inbound endpoint), not fetched — its type has
      no engine-scannable table and no adapter row-fetch, so a build would refuse it;
    - one replicated row by row (REQ-1865, where the engine cannot attach its source): its rows
      are fetched by key when a statement asks for them, never ahead of one;
    - one with a parameter column: it is a function of its arguments, with no whole to copy.

    The one answer for convergence (no build is requested), the read backstop (no build is
    requested or awaited) and the build itself (it refuses). ``table`` is a registered table as
    the registry gives it, a row or a model; ``engine`` the runtime or the federation engine."""
    from provisa.core.change_signal import PUSH_SOURCE_TYPES

    if _plain(source.type) in PUSH_SOURCE_TYPES:
        return False
    if any(_field(c, "native_filter_type") is not None for c in _field(table, "columns")):
        return False
    return not row_level(source, table, engine)


def row_level(source: Any, table: Any, engine: Any) -> bool:
    """Whether ``table`` is replicated row by row (REQ-1865): its row_materialize flag is set and
    ``engine`` cannot attach its source. Its rows are fetched by key into a row cache at its
    replica address, under bookkeeping columns of its own; it has no whole-table replica."""
    from provisa.federation.strategy import engine_attaches
    from provisa.jdbc_source.attach import reach_type

    return bool(_field(table, "row_materialize")) and not engine_attaches(
        engine, reach_type(source, engine)
    )


def builds_here(home_region: str | None) -> bool:
    """Whether this node builds a replica of a table whose data lives in ``home_region`` (the
    region the table names — ``home_region``): the one question convergence and Hot
    promotion ask (REQ-1921/1922). A table naming no region is built in every region, each into
    its own store; a table naming one is built only by that region's nodes, and read from there by
    the org's other regions."""
    from provisa.core import process_region

    return home_region is None or home_region == process_region.region()


def home_region(registration: Any) -> str | None:
    """The region a registered table's data lives in: the one the table names, None for none
    (REQ-1921, "a table carries its own region"). Its source's region is only the admin form's
    default for a new table; it decides nothing about where copies live."""
    return registration["region"] if isinstance(registration, dict) else registration.region


async def homed_here(state: Any) -> frozenset[replica_state.TableKey]:
    """The registered tables homed in this node's region (REQ-1921): each names this region.
    A table naming no region is homed nowhere; it is built in every region for itself."""
    from provisa.federation.registry_view import registered_tables

    return frozenset(
        (t.source_id, t.schema_name, t.table_name)
        for t in await registered_tables(state)
        if home_region(t) is not None and builds_here(home_region(t))
    )


@dataclass
class Converged:
    """What one pass did."""

    requested: list[ReplicaKey] = field(default_factory=list)
    retired: list[ReplicaKey] = field(default_factory=list)
    kept: list[ReplicaKey] = field(default_factory=list)  # un-retired: declared again
    not_serving: list[ReplicaKey] = field(default_factory=list)


#: The last convergence failure per org (None: the default org): when, on which replica, why.
#: Cleared by the next pass of that org that succeeds. Read by the admin build query.
last_error: dict[str | None, dict] = {}


async def wanted_shapes(
    state: Any, whole: AbstractSet[ReplicaKey] | None = None, *, address_org: str | None = None
) -> dict[ReplicaKey, tuple[str, list[tuple[str, str]]]]:
    """What a build of each replica of the org ``state`` serves would record: its definition
    (:func:`definition_hash`) and its columns, for each table whose columns are all resolved --
    of ``whole`` when given. ``address_org`` names the org whose replica address the definition
    is for, when it is not the bound one (REQ-2006: a demo sandbox's copy of its template's
    replicas carries the definition the sandbox's own convergence will want)."""
    from provisa.federation.replica_address import replica_address
    from provisa.federation.replica_routing import landing_worklist

    engine = state.federation_engine.engine
    backend = engine.backend
    shapes: dict[ReplicaKey, tuple[str, list[tuple[str, str]]]] = {}
    worklist = await landing_worklist(engine, state)
    for src, schema_name, table_name, columns, pk_columns, landing_filter in worklist:
        key = (src.id, schema_name, table_name)
        if whole is not None and key not in whole:
            continue
        address = (
            backend.replica_address(
                state, source_id=src.id, schema_name=schema_name, table_name=table_name
            )
            if address_org is None
            else replica_address(
                org_id=address_org, source_id=src.id, schema_name=schema_name, table_name=table_name
            )
        )
        shapes[key] = (
            definition_hash(src, address, columns, pk_columns, landing_filter=landing_filter),
            columns,
        )
    return shapes


async def converge_replicas(state: Any) -> Converged:
    """Bring the state store in line with what the model of the org ``state`` serves declares
    (see the module's docstring). Raises what fails; :func:`converge_logged` is the entry that
    records and logs a failure instead."""
    from provisa.federation import replica_builds
    from provisa.federation.replica_routing import replica_tables
    from provisa.federation.replica_state_view import view_for

    engine = state.federation_engine.engine
    stamp = state.model_stamp
    store = replica_builds.store_identity(state)
    org_id = _org()

    served = [
        ((src.id, reg["schema_name"], reg["table_name"]), src, reg)
        for src, reg in await replica_tables(engine, state)
    ]
    declared = {key for key, _src, _reg in served}
    homes = {key: home_region(reg) for key, src, reg in served}
    # Of those, the ones a build makes: a row-level or parameterized table is declared (its
    # table at the resolver's address is never retired) and never built.
    whole = {key for key, src, reg in served if whole_copy(src, reg, engine)}
    # The tables of those whose columns are all resolved: what a build needs. One whose type
    # is not resolved yet is declared (never retired) and built once it is.
    shapes = await wanted_shapes(state, whole)
    # REQ-1921: the tables homed in this region, whatever their own setting (live or replica):
    # a calling region's replica of one is kept here while it is homed here, read live at home
    # or not.
    homed = await homed_here(state)

    done = Converged()
    now = datetime.now(UTC)
    view = view_for(state)
    async with state.tenant_db.acquire() as conn:
        records = {r.key: r for r in await replica_state.read_all(conn)}
        for key in sorted(declared):
            if not builds_here(homes[key]):
                continue
            record = records.get(key)
            if record is not None and record.retired_at is not None:
                if await replica_state.unretire(conn, key):
                    done.kept.append(key)
            shape = shapes.get(key)
            if shape is None:
                continue
            if record is not None and behind(record, stamp):
                # The newer model has asked for what it wants of it; asked again by this one, the
                # two would build it over each other until this process loads that model.
                view.await_definition(org_id, key, None)
                continue
            wanted_hash, columns = shape
            built = record is not None and record.exists_in(store)
            serving = built and still_answers(
                record.definition_hash,  # type: ignore[union-attr]
                record.built_columns,  # type: ignore[union-attr]
                columns,
                built_filter(wanted_hash),
            )
            # A standing replica that cannot answer the model is not read until a build of the
            # model's definition has completed (the read backstop asks the view).
            view.await_definition(org_id, key, wanted_hash if built and not serving else None)
            if built and not serving:
                done.not_serving.append(key)
            if built and not needs_build(
                record.definition_hash,  # type: ignore[union-attr]
                record.built_columns,  # type: ignore[union-attr]
                wanted_hash,
                columns,
            ):
                continue
            reason = replica_state.REASON_DEFINITION if built else replica_state.REASON_MODEL
            if await replica_state.request_build(
                conn, key, reason, model_stamp=stamp, now=now, unless_built=(store, wanted_hash)
            ):
                done.requested.append(key)
        for key, record in sorted(records.items()):
            # REQ-1922: a copy of a table declared but kept in another region (it named none,
            # or another, when this region built it) holds data this region may not keep: it
            # goes exactly as an undeclared one does. REQ-1921: a calling region's replica of a
            # homed table stays while its table is registered and homed here.
            table = (key[0], key[1], key[2])
            if replica_state.calling_region(key) is not None:
                keep = table in homed
            else:
                keep = table in declared and builds_here(homes[table])
            if keep or record.retired_at is not None:
                continue
            if behind(record, stamp):
                continue  # requested under a newer model than this node has loaded: not gone
            if await replica_state.retire(conn, key, now=now):
                done.retired.append(key)
    if done.requested:
        replica_builds.kick(org_id)
    return done


async def converge_logged(state: Any) -> None:
    """:func:`converge_replicas` for a caller that must not fail with it (the model build it
    runs after must not wait on, or be stopped by, a replica store or a source). A failure is
    logged at ERROR with the org and the cause, and kept as the org's last convergence error
    until a pass succeeds, so an operator sees that replicas are not converging."""
    org_id = _org()
    if getattr(state, "federation_engine", None) is None or state.tenant_db is None:
        return  # no engine or no tenant plane yet: there are no replicas to converge
    if not runs_jobs_of(org_id):
        # Judged by this tier's engine, which reads a file in place, the copies the deployment's
        # engine reads would be retired as undeclared, then dropped.
        return
    try:
        done = await converge_replicas(state)
    except RuntimeNotBuilt as gone:
        # Detached from the build it follows, the pass can outlive that build's runtime.
        left_to_the_next_runtime(gone, "replica convergence")
        return
    except Exception as exc:  # allow-ble: recorded for the operator and logged; the model build this runs after must not depend on a replica store (the rule model_reload.reconcile_sources follows)
        last_error[org_id] = {
            "at": datetime.now(UTC),
            "key": getattr(exc, "key", None),
            "cause": f"{type(exc).__name__}: {exc}",
        }
        log.error(
            "replicas of org %s did not converge (%s): %s",
            org_id,
            ".".join(getattr(exc, "key", None) or ("-",)),
            exc,
            exc_info=exc,
        )
        return
    last_error.pop(org_id, None)
    if done.requested or done.retired or done.kept:
        log.info(
            "replicas converged: %d build(s) requested, %d retired, %d kept",
            len(done.requested),
            len(done.retired),
            len(done.kept),
        )


def _org() -> str | None:
    from provisa.core.request_context import current_org

    return current_org.get(None)


def drop_grace_seconds() -> float:
    """How long a retired replica stands before it is dropped: twice the model reload interval
    (every live node has reloaded and stopped routing to it) plus the longest request timeout
    (every statement already addressed at it has ended)."""
    from provisa.core import settings_registry

    longest = float(settings_registry.value("limits.request_timeout"))
    for seconds in settings_registry.value("limits.request_timeouts").values():
        if seconds is not None:
            longest = max(longest, float(seconds))
    return 2 * float(settings_registry.value("config.reload_interval")) + longest


async def drop_retired(state: Any, locks: Any, org_id: str) -> list[ReplicaKey]:
    """Drop every retired replica whose wait is over: its table in the store, then its record.
    ``locks`` is the process's :class:`~provisa.federation.replica_locks.BuildLocks`; a claim
    is opened only when something is due. A replica whose lock is held (a build finishing,
    another node's drop) is left for the next pass. Returns the replicas dropped."""
    before = datetime.now(UTC) - timedelta(seconds=drop_grace_seconds())
    async with state.tenant_db.acquire() as conn:
        due = await replica_state.retired_before(conn, before)
    if not due:
        return []
    dropped: list[ReplicaKey] = []
    claim = locks.claim()
    try:
        for key in due:
            if not claim.try_replica(org_id, key):
                continue
            try:
                async with state.tenant_db.acquire() as conn:
                    # Declared again since it was found due: it keeps its table.
                    if not await replica_state.unbuild_retired(conn, key):
                        continue
                await drop_replica_table(state, key)
                async with state.tenant_db.acquire() as conn:
                    # Only a record still retired goes: one declared again meanwhile keeps its
                    # row (its table is gone, so its next convergence asks for a build).
                    if await replica_state.forget(conn, key):
                        dropped.append(key)
            finally:
                claim.release_replica(org_id, key)
    finally:
        claim.close()
    if dropped:
        log.info(
            "replicas dropped (no longer declared, or kept in another region): %s",
            [".".join(k) for k in dropped],
        )
    return dropped


async def drop_replica_table(state: Any, key: ReplicaKey) -> None:
    """Remove the table of the replica ``key`` from this engine's store, at the address the
    resolver gives for it — never any other table."""
    from provisa.federation.replica_parties import StoreReadingEngine

    backend = state.federation_engine.engine.backend
    address = backend.replica_address(
        state,
        source_id=key[0],
        schema_name=key[1],
        table_name=key[2],
        for_region=replica_state.calling_region(key),  # REQ-1921: a calling region's own
    )
    target = backend.replica_target(
        state,
        address=address,
        args=SimpleNamespace(columns=[], pk_columns=[]),
        engine=StoreReadingEngine(backend, state),
    )
    await target.drop()
    from provisa.federation.store_writer import forget_ensured

    forget_ensured(address.schema, address.table)  # gone: the row cache ensures it again
