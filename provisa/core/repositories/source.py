# Copyright (c) 2026 Kenneth Stott
# Canary: e810f1db-4864-4c73-9f15-6e457a526e56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Source repository — CRUD for data sources, via SQLAlchemy Core (dialect-portable)."""

# Requirements: REQ-012, REQ-013, REQ-014, REQ-250, REQ-1695, REQ-2248

from provisa.core import model_change, model_uri
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete as _delete, insert, select, update

from provisa.core.engine_shard import EngineShardRefused, bound_org_shard
from provisa.core.host_code import refuse_producer_command
from provisa.core.models import BUILT_IN_SOURCE_IDS, Source, SourceSetupOutcomes
from provisa.core.repositories import exported_uri, retirement
from provisa.core.repositories.consequences import admit_delete
from provisa.core.repositories.integrity import Dependent, ObjectRef, rekey, remove_parts
from provisa.core.schema_org import registered_tables, sources

if TYPE_CHECKING:
    from provisa.core.database import Connection


#: REQ-1919: the stored settings the admin's source form does not carry. An edit through the form
#: keeps each as the store holds it.
KEPT_ON_FORM_EDIT: tuple[str, ...] = (
    "base_url",
    "pool_min",
    "pool_max",
    "use_pgbouncer",
    "pgbouncer_port",
    "producer_command",
    "cache_catalog",
    "cache_schema",
    "approval_hook",  # REQ-204: kept unless the form carries it (SourceInput.approval_hook)
    "is_system",
    "allowed_domains",
    "gql_naming_convention",
    "brand_setup",  # REQ-1923: set by the brand's own add (graphql_remote_router)
)


def _source_values(source: Source) -> dict:
    return {
        "id": source.id,
        "type": source.type.value,
        "host": source.host,
        "port": source.port,
        "database": source.database,
        "username": source.username,
        "dialect": source.dialect or "",
        "path": source.path,
        "description": source.description,
        # JSON columns take Python objects directly — SQLAlchemy serializes per dialect.
        "mapping": source.mapping or {},
        "federation_hints": source.federation_hints or {},
        "brand_setup": source.brand_setup,  # REQ-1923
        "cdc": source.cdc.model_dump() if source.cdc else None,  # REQ-824
        "change_signal": getattr(source, "change_signal", "ttl"),  # REQ-929
        "load_protected": getattr(source, "load_protected", False),  # REQ-1141
        "off_peak_window": getattr(source, "off_peak_window", None),  # REQ-1141
        "off_peak_tz": getattr(source, "off_peak_tz", "UTC"),  # REQ-1141
        "cache_enabled": source.cache_enabled,
        "cache_ttl": source.cache_ttl,
        "replicate": source.replicate,  # REQ-826
        "region": source.region,  # REQ-1921
        "max_live_concurrency": source.max_live_concurrency,  # REQ-1909
        "sentinel_path": source.sentinel_path,  # REQ-1148
        "download_from": source.download_from,  # REQ-2113
        "freshness_gate": source.freshness_gate,  # REQ-860
        # REQ-1919: every setting a configuration can give a source is the store's to hold.
        "base_url": source.base_url,
        "pool_min": source.pool_min,
        "pool_max": source.pool_max,
        "use_pgbouncer": source.use_pgbouncer,
        "pgbouncer_port": source.pgbouncer_port,
        "producer_command": source.producer_command,
        "cache_catalog": source.cache_catalog,
        "cache_schema": source.cache_schema,
        "approval_hook": source.approval_hook,
        "is_system": source.is_system,
        "allowed_domains": list(source.allowed_domains),
        "gql_naming_convention": source.gql_naming_convention,
        # REQ-1695: the REFERENCE, never the credential. ``Source.password`` is documented as a
        # secret reference (provisa/core/models.py) and the mutation layer has already put any
        # literal a person typed into the org vault, so what arrives here is ``${provider:name}``
        # or the empty string.
        "password_ref": source.password,
    }


def source_from_row(row: dict) -> Source:  # REQ-1695
    """A Source from a control-plane row, with ``password_ref`` read back as ``Source.password``.

    The one mapper every reader of a ``sources`` row goes through, so the column and the model
    field cannot drift apart. The names differ deliberately: the column says what it holds (a
    reference) and the model field says what it is used as (the password, once resolved).
    """
    fields = {k: v for k, v in row.items() if k in Source.model_fields and v is not None}
    fields["password"] = row["password_ref"]
    # Rows saved between d7daab1f6 and REQ-1923's column hold a brand's setup as a dict in
    # federation_hints (a map of strings), which fails every read. Read it as brand_setup; the
    # next save writes the new shape, so no row is rewritten here.
    hints = fields.get("federation_hints")
    if isinstance(hints, dict) and isinstance(hints.get("brand_setup"), dict):
        hints = dict(hints)
        legacy_setup = hints.pop("brand_setup")
        fields["federation_hints"] = hints
        if not fields.get("brand_setup"):
            fields["brand_setup"] = legacy_setup
    return Source.model_validate(fields)


class RedisSourceRefused(EngineShardRefused):
    """A Redis source for an org whose engine is a provisioned shard, refused when it is saved."""

    code = "sources.redis_needs_engine_files"

    def __init__(self, source_id: str, shard: str) -> None:
        super().__init__(
            f"Redis source {source_id!r} cannot be read by this organization's engine (shard "
            f"{shard}): Trino reads a Redis source's tables from description files in a directory "
            "of its catalog's own, which a hosted engine cannot be given",
            source_id,
            shard,
        )


def refuse_on_engine_shard(source: Source) -> None:  # REQ-2073
    """Refuse a Redis source where the org's engine is a provisioned shard. Its catalog reads its
    tables from description files in a directory of its own (trino_catalog_files.with_catalog_dirs),
    which a running shard cannot be given; refused here, when the source is saved, so it never
    reaches the catalog registration at boot (core.catalog.create_catalog)."""
    if source.type.value != "redis":
        return
    shard = bound_org_shard()
    if shard is not None:
        raise RedisSourceRefused(source.id, shard)


async def upsert(  # REQ-012, REQ-250, REQ-1919, REQ-2262
    conn: "Connection",
    source: Source,
    *,
    withdrawn: bool | None = None,
    setup_outcomes: SourceSetupOutcomes | None = None,
) -> None:
    """Create the source, or replace its definition.

    REQ-1921: ``withdrawn`` is written only when given -- by a configuration, which carries it as
    the store holds it. Every other save keeps what is held (a new source is live): a source is
    withdrawn and put back only by ``withdrawSource`` / ``putBackSource``.

    REQ-2262: ``setup_outcomes`` likewise -- given by a configuration; every other save keeps
    what is held, and the setup stepper records it through :func:`set_setup_outcomes`."""
    # REQ-2134: a producer command is host code; config load, a config import and the admin API
    # all save through here and ``create``.
    refuse_producer_command(source.id, source.producer_command)
    model_change.name("upsert", model_change.uri(model_uri.source_uri, source.id))  # REQ-1524
    from provisa.core.repositories.region import require_selected
    from provisa.security.sandbox_egress import pinned_source

    refuse_on_engine_shard(source)  # REQ-2073
    # REQ-2006: a sandbox org's source reaches only its demo's own destinations and public ones.
    pinned_source(source)

    await require_selected(conn, f"source {source.id}", source.region)  # REQ-1921
    values = await owned_if_reconnected(conn, _source_values(source))
    if withdrawn is not None:
        values["withdrawn"] = withdrawn
    if setup_outcomes is not None:
        values["setup_outcomes"] = setup_outcomes.model_dump(mode="json")
    await conn.upsert(
        sources,
        values,
        index_elements=["id"],
        update_columns=[c for c in values if c != "id"],
    )


async def create(conn: "Connection", source: Source) -> None:  # REQ-012, REQ-2006
    """Write a NEW source: an INSERT, so two creates of one id that both found it free race in the
    database, and the second is refused (:class:`SourceIdTaken`) instead of overwriting the first."""
    from sqlalchemy.exc import IntegrityError

    refuse_producer_command(source.id, source.producer_command)  # REQ-2134, as upsert
    model_change.name("create", model_change.uri(model_uri.source_uri, source.id))  # REQ-1524
    from provisa.core.repositories.region import require_selected
    from provisa.security.sandbox_egress import pinned_source

    refuse_on_engine_shard(source)  # REQ-2073
    pinned_source(source)  # REQ-2006, as upsert
    await require_selected(conn, f"source {source.id}", source.region)  # REQ-1921
    try:
        await conn.execute_core(sources.insert().values(**_source_values(source)))
    except IntegrityError as exc:
        raise SourceIdTaken(source.id) from exc


def reconnects(stored: dict | None, source: Source) -> bool:  # REQ-205
    """Whether saving ``source`` over the row ``stored`` reaches another database than the row
    does: what is connected from the row does not answer for it. True for a new source."""
    from provisa.core.env_classes import BINDING_COLUMNS

    if stored is None:
        return True
    values = _source_values(source)
    columns = (BINDING_COLUMNS["sources"] & values.keys()) | {"type", "base_url"}
    return any(values[c] != stored[c] for c in columns)


async def owned_if_reconnected(conn: "Connection", values: dict) -> dict:  # REQ-1942
    """``values`` -- a ``sources`` row about to be written -- marked the environment's OWN when
    they change the connection of a source whose connection was copied from the parent or is none:
    a connection edited in an environment is one it gave itself. A new row is its own already
    (the column's default); an edit that leaves the connection as it is keeps its binding."""
    from provisa.core.env_classes import BINDING_COLUMN, BINDING_COLUMNS, OWN, SYNTHETIC

    existing = await get(conn, values["id"])
    if existing is None or existing[BINDING_COLUMN] == OWN:
        return values
    columns = BINDING_COLUMNS["sources"] & values.keys()
    if existing[BINDING_COLUMN] == SYNTHETIC:
        # REQ-1942: a source bound to the synthetic store that a developer edits -- back to an
        # API of their own, say -- is theirs from then on: its type is part of that binding.
        if all(values[c] == existing[c] for c in columns | {"type"}):
            return values
        return {**values, "synthetic": None, BINDING_COLUMN: OWN}
    if all(values[c] == existing[c] for c in columns):
        return values
    return {**values, BINDING_COLUMN: OWN}


async def count_billable(conn: "Connection") -> int:  # REQ-1513
    """How many sources the org has registered — the number a plan's source ceiling is read against.

    The built-in rows are excluded: they are seeded by Provisa into every org, so counting them
    would spend part of the allowance the customer bought before the customer registered anything.
    A retired source is not counted (REQ-2248).
    """
    from sqlalchemy import func

    from provisa.core.models import BUILT_IN_SOURCE_IDS

    result = await conn.execute_core(
        select(func.count())
        .select_from(sources)
        .where(sources.c.id.notin_(sorted(BUILT_IN_SOURCE_IDS)), sources.c.retired.is_(False))
    )
    row = result.fetchone()
    assert row is not None  # COUNT over an empty table is a row holding 0, never no row
    return int(row[0])


async def get(conn: "Connection", source_id: str) -> dict | None:  # REQ-012
    """The source at ``source_id``. A retired source is under a key of its own (REQ-2248:
    :func:`provisa.core.repositories.retirement.retired_key`), so a live id never finds one."""
    result = await conn.execute_core(select(sources).where(sources.c.id == source_id))
    row = result.fetchone()
    return dict(row._mapping) if row is not None else None


async def get_many(conn: "Connection", source_ids: list[str]) -> dict[str, dict]:
    """The sources at ``source_ids``, by id (:func:`get`); one that is not there is absent."""
    result = await conn.execute_core(select(sources).where(sources.c.id.in_(source_ids)))
    return {r._mapping["id"]: dict(r._mapping) for r in result.fetchall()}


async def list_all(conn: "Connection", *, retired: bool = False) -> list[dict]:  # REQ-012
    """Every source in service; ``retired`` lists the retired ones instead (REQ-2248), each with
    who retired it, when and why, and the id it had (``retired_id``)."""
    result = await conn.execute_core(
        select(sources).where(sources.c.retired.is_(retired)).order_by(sources.c.id)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def list_in_production(conn: "Connection") -> list[dict]:  # REQ-1921
    """Every source in service that is not withdrawn: the ones an engine attaches, a pool
    connects to and a schema build reads. A withdrawn source is still listed by
    :func:`list_all` -- its definition and grants stay -- but nothing reaches it."""
    result = await conn.execute_core(
        select(sources)
        .where(sources.c.retired.is_(False), sources.c.withdrawn.is_(False))
        .order_by(sources.c.id)
    )
    return [dict(r._mapping) for r in result.fetchall()]


async def withdrawn_ids(conn: "Connection") -> frozenset[str]:  # REQ-1921
    """The ids of the withdrawn sources in service: attached by no engine, given no pool."""
    result = await conn.execute_core(
        select(sources.c.id).where(sources.c.retired.is_(False), sources.c.withdrawn.is_(True))
    )
    return frozenset(r.id for r in result.fetchall())


async def save_row(  # REQ-1919, REQ-2308
    conn: "Connection",
    values: dict[str, Any],
    *,
    update_columns: "Sequence[str]",
    set_extra: dict[str, Any] | None = None,
) -> None:
    """Create the source the stored row ``values`` describes, or set ``update_columns`` (and the
    expressions in ``set_extra``) on the one held at its id: a built-in source a boot seeds, a
    remote source its router registers itself. An empty ``update_columns`` leaves a held source
    as it is."""
    model_change.name("upsert", model_change.uri(model_uri.source_uri, values["id"]))  # REQ-1524
    await conn.upsert(
        sources,
        values,
        index_elements=["id"],
        update_columns=list(update_columns),
        set_extra=set_extra,
    )


async def update_values(  # REQ-1919, REQ-2308
    conn: "Connection", source_id: str, values: dict[str, Any]
) -> int:
    """Set ``values`` on the source at ``source_id``: a setting saved on its own (its cache, its
    replication, its load window, its naming, the domains it allows, its mapping). Returns the row
    count changed, 0 when there is no such source. Its id is changed only by :func:`rename`."""
    if "id" in values:
        raise ValueError(f"source {source_id!r}: its id is changed by rename, not update_values")
    model_change.name("update", model_change.uri(model_uri.source_uri, source_id))  # REQ-1524
    result = await conn.execute_core(
        update(sources).where(sources.c.id == source_id).values(**values)
    )
    return int(result.rowcount or 0)


async def set_withdrawn(conn: "Connection", source_id: str, withdrawn: bool) -> bool:  # REQ-1921
    """Withdraw the source in service at ``source_id`` (True) or put it back (False). False when
    there is no such source."""
    model_change.name(  # REQ-1524
        "withdraw" if withdrawn else "put back", model_change.uri(model_uri.source_uri, source_id)
    )
    done = await conn.execute_core(
        update(sources)
        .where(sources.c.id == source_id, sources.c.retired.is_(False))
        .values(withdrawn=withdrawn)
    )
    return (done.rowcount or 0) > 0


async def set_setup_outcomes(  # REQ-2262
    conn: "Connection", source_id: str, outcomes: SourceSetupOutcomes
) -> SourceSetupOutcomes | None:
    """Record what became of each step of the setup of the source in service at ``source_id``,
    replacing what was held, and return what is now held; None when there is no such source.

    ``decided_at`` is the store's: the time of the write when it leaves every step decided (the
    tables registered after it, related to nothing, are what the collapsed line hints at), and
    cleared while any step is open (Run setup again clears all)."""
    from datetime import datetime, timezone

    decided_at = datetime.now(timezone.utc).isoformat() if outcomes.all_decided() else None
    stored = outcomes.model_copy(update={"decided_at": decided_at})
    model_change.name(  # REQ-1524
        "set setup outcomes", model_change.uri(model_uri.source_uri, source_id)
    )
    done = await conn.execute_core(
        update(sources)
        .where(sources.c.id == source_id, sources.c.retired.is_(False))
        .values(setup_outcomes=stored.model_dump(mode="json"))
    )
    return stored if (done.rowcount or 0) > 0 else None


class SourceDeleteRefused(Exception):
    """A source that may not be deleted, and why. ``reason`` is ``"system"`` (a source the
    deployment keeps) or ``"dependents"`` (objects refer to it; ``dependents`` lists them)."""

    def __init__(
        self, source_id: str, reason: str, dependents: "list[Dependent] | None" = None
    ) -> None:
        self.source_id = source_id
        self.reason = reason
        self.dependents = dependents or []
        # What a refusal says before naming its dependents (REQ-2152: the API layer names only
        # those its caller may read).
        self.lead = f"Source {source_id!r} is still referred to by"
        if reason == "dependents":
            named = ", ".join(f"{d.ref.kind} {d.ref.id}" for d in self.dependents)
            message = f"Source {source_id!r} is still referred to by: {named}"
        else:
            message = f"Source {source_id!r} is a system source and cannot be deleted"
        super().__init__(message)


async def _retire_held_logs(
    conn: "Connection", source_id: str, reason: str | None
) -> None:  # REQ-2451
    """Retire the tables of the logs ``source_id`` holds: a source's own log goes with it, and is
    read no more. One that other objects read stops the source's deletion, named by them."""
    from provisa.core.repositories import table as table_repo
    from provisa.logs.held import tables

    for row in (await tables(conn, source_id)).values():
        try:
            await table_repo.delete(conn, row["id"], reason=reason)
        except table_repo.TableDeleteRefused as refused:
            raise SourceDeleteRefused(source_id, "dependents", refused.dependents) from refused


async def delete(  # REQ-014, REQ-1918, REQ-2248
    conn: "Connection", source_id: str, *, reason: str | None = None
) -> bool:
    """Delete one source: THE delete, for every surface. It RETIRES the source (REQ-2248): the
    row and everything attached to it are kept, marked retired with ``reason``, the acting person
    and the time, together with the retired tables it holds. False when there is no such source.

    Refused (:class:`SourceDeleteRefused`), naming each dependent, while a live table is
    registered against it or a live command is bound to it: the operator removes those first,
    each through its own action. A source the deployment keeps is refused.

    A retired source is hidden and leaves its id free: its row, its parts and its retired tables
    move to a key of its own (:func:`retirement.retired_key`), and ``retired_id`` keeps the id it
    had, for :func:`restore`. One transaction; nothing is removed.
    """
    model_change.name("retire", model_change.uri(model_uri.source_uri, source_id))  # REQ-1524
    ref = ObjectRef("source", source_id)
    async with conn.transaction():
        if await get(conn, source_id) is None:
            return False
        if source_id in BUILT_IN_SOURCE_IDS:
            raise SourceDeleteRefused(source_id, "system")
        await _retire_held_logs(conn, source_id, reason)
        await admit_delete(
            conn, ref, lambda blocking: SourceDeleteRefused(source_id, "dependents", blocking)
        )
        key = retirement.retired_key(source_id)
        await rekey(conn, "source", source_id, key)
        await conn.execute_core(
            update(sources)
            .where(sources.c.id == key)
            .values(**retirement.values(reason), retired_id=source_id)
        )
    return True


async def restore(conn: "Connection", key: str) -> bool:  # REQ-2248
    """Restore the retired source kept at ``key``: back at the id it had, its retirement cleared,
    with the tables it holds restored. Refused (:class:`retirement.NameHeld`) while a live source
    holds that id. False when there is no retired source at ``key``."""
    async with conn.transaction():
        row = await get(conn, key)
        if row is None or not row["retired"]:
            return False
        live_id = row["retired_id"]
        model_change.name("restore", model_change.uri(model_uri.source_uri, live_id))  # REQ-1524
        if await get(conn, live_id) is not None:
            raise retirement.NameHeld("source", live_id, f"source {live_id!r}")
        await rekey(conn, "source", key, live_id)
        await conn.execute_core(
            update(sources)
            .where(sources.c.id == live_id)
            .values(**retirement.cleared(), retired_id=None)
        )
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.source_id == live_id, registered_tables.c.retired.is_(True))
            .values(**retirement.cleared())
        )
    return True


async def discard(conn: "Connection", source_id: str) -> None:
    """Remove a source's parts and its row WITHOUT asking the guard: for a caller that has
    already established it may go — :func:`delete`."""
    await remove_parts(conn, ObjectRef("source", source_id))
    await conn.execute_core(_delete(sources).where(sources.c.id == source_id))


async def remove_where(conn: "Connection", *where) -> None:
    """Remove every source matching ``where`` (clauses on ``sources``) — for the startup seed
    removing a built-in row it wrote (REQ-2248, amended 2026-11-15: a startup seed may delete Provisa's own
    built-in rows that it no longer declares). It is not a deletion of one object and does not
    ask the dependency guard."""
    await conn.execute_core(_delete(sources).where(*where))


class SourceIdTaken(ValueError):
    """A rename or a create onto the id of another source: refused, naming it (a create's, when
    another create took the id after it was judged free)."""

    def __init__(self, source_id: str) -> None:
        self.source_id = source_id
        super().__init__(f"Source {source_id!r} already exists")


async def rename(conn: "Connection", old_id: str, new_id: str) -> bool:  # REQ-012
    """Rename a source: copy to new_id, retarget registered_tables, delete old_id. A rename onto
    an existing source's id is refused (:class:`SourceIdTaken`); one onto its own id changes
    nothing."""
    async with conn.transaction():
        result = await conn.execute_core(select(sources).where(sources.c.id == old_id))
        row = result.fetchone()
        if row is None:
            return False
        if new_id == old_id:
            return True
        if await get(conn, new_id) is not None:
            raise SourceIdTaken(new_id)
        vals = dict(row._mapping)
        vals["id"] = new_id
        await conn.execute_core(insert(sources).values(**vals))
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.source_id == old_id)
            .values(source_id=new_id)
        )
        await conn.execute_core(_delete(sources).where(sources.c.id == old_id))
        # REQ-2294: the source's published URIs stay its own, so they export as its aliases.
        await exported_uri.rekey(
            conn, exported_uri.source_object(old_id), exported_uri.source_object(new_id)
        )
    return True
