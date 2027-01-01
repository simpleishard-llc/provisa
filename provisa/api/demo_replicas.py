# Copyright (c) 2026 Kenneth Stott
# Canary: 8ce03dc0-c82b-4c52-8d43-bea87b27f9e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo's replicas, landed once and copied everywhere else (REQ-2006).

A demo is seeded when its bundle is built (REQ-2049), never at a visitor's request and never on
the deployment: the bundle build lands the demo's template once, against the demo's own sources,
and writes the template's replicas out as the demo's SEED -- ``seeded/replicas.duckdb`` beside its
demo.yaml, and ``seeded/replicas.json``, the record of each replica. The bundle carries the seed.

When the sandbox tier starts, a template whose replicas are not landed ADOPTS the seed: the
tables are copied into the template's own store and recorded as built for that store and for the
template's model as this deployment has it. A visitor's sandbox is then a copy of the template's
replicas in turn (demo_sandbox.py). None of these copies reads a demo's source: the template's and
the sandboxes' sources replicate always and are refreshed only on a signal (demo_templates), so a
deployment needs none of a demo's databases running.

Each copy's record carries the definition its own convergence computes -- the address a replica
is written at names the org, and the source's identity is the deployment's -- so nothing the copy
records is rebuilt for being recorded under another org's or another build's digest.

A demo's bitemporal views (REQ-1162) keep history no rebuild from its sources can give back: each
version its build's setup appended, as its sources changed. Their append logs travel the same way
-- written out by the bundle build after the setup (``seeded/views.duckdb`` and
``seeded/views.json``), copied into the template's store when its runtime is built, and from the
template into each sandbox's. A refresh over sources unchanged since then appends nothing, so the
history is the vault's own wherever the demo runs.

The records of the refreshes that built that history (REQ-862: ``ops.mv_refresh_lineage``, what
each was built from) travel with it -- written out by the build beside the append logs
(``seeded/refresh_lineage.parquet``) and landed as the template's, then each sandbox's, wherever
the history is copied. They are the records of those builds, carried, not new ones: their times
and traces are as recorded, so a time read from them falls where it fell against that history.
"""

# Requirements: REQ-2006, REQ-1992, REQ-1920

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: The seed of a published demo, beside its demo.yaml.
SEED_DIR = "seeded"
SEED_STORE = "replicas.duckdb"
SEED_RECORD = "replicas.json"

#: A demo's bitemporal views' append logs, beside its seed (REQ-1162).
VIEWS_STORE = "views.duckdb"
VIEWS_RECORD = "views.json"
#: The refreshes that built them, as each refresh's record has it (REQ-862).
REFRESHES_STORE = "refresh_lineage.parquet"
_VIEWS_SCHEMA = "views"

#: The fields of a replica's record a seed carries; every other one is the copy's own.
_SEED_FIELDS = (
    "source_id",
    "schema_name",
    "table_name",
    "rows_copied",
    "completed_rows",
    "content_hash",
    "built_columns",
    "build_method",
    "load_kind",
)


def store_identity(org_id: str, store: str | None = None) -> str:
    """What a replica built by ``org_id``'s own engine records as its store: the build's own
    reading (replica_builds.store_identity) of the engine an org of the sandbox tier runs, landing
    in its embedded file -- or in ``store``, its region's (REQ-2068, demo_region_seed)."""
    from types import SimpleNamespace

    from provisa.api.sandbox_tier import SANDBOX_ENGINE_KIND
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.federation.engine import build_engine, embedded_store_dsn
    from provisa.federation.replica_builds import store_identity as build_identity

    engine = build_engine(SANDBOX_ENGINE_KIND)
    engine.pin_materialize_store(store if store is not None else embedded_store_dsn(org_id))
    # Read as the build reads it: with org_id bound, not whichever org the caller is bound to --
    # the regions tier's boot org runs an engine of its own, the template org does not.
    token = set_current_org(org_id)
    try:
        return build_identity(SimpleNamespace(federation_engine=SimpleNamespace(engine=engine)))
    finally:
        reset_current_org(token)


def _store_path(org_id: str) -> str:
    from provisa.federation.engine import embedded_store_dsn

    return embedded_store_dsn(org_id).removeprefix("duckdb:///")


def _replicas_schema(org_id: str) -> str:
    from provisa.core.environments import org_schema
    from provisa.federation.replica_address import REPLICAS_SUFFIX

    return org_schema(org_id, None, REPLICAS_SUFFIX)


def _views_schema(org_id: str) -> str:
    from provisa.core.environments import org_schema
    from provisa.federation.replica_address import MVS_SUFFIX

    return org_schema(org_id, None, MVS_SUFFIX)


def _template_data(template_org: str) -> list[str]:
    """The tables of the template's replicas schema but those an entity build stages its work in
    (demo_region_seed.entity_build_tables): the build's, not the template's data. A copy or an
    export names these, so a stage table a build makes or drops meanwhile is never among them."""
    from provisa.api.demo_region_seed import entity_build_tables
    from provisa.federation.materialize_broker import get_broker

    building = entity_build_tables(template_org)
    held = get_broker(_store_path(template_org)).tables(_replicas_schema(template_org))
    return sorted(name for name in held if name not in building)


def bitemporal_view_tables(config: Any) -> list[str]:
    """The stored tables of a configuration's bitemporal materialized views (REQ-1162): each one's
    append log, by name."""
    return sorted(bitemporal_view_builds(config).values())


def bitemporal_view_builds(config: Any) -> dict[str, str]:
    """The append logs of a configuration's bitemporal materialized views (REQ-1162), by build
    id."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.view_builds import view_build_id
    from provisa.federation.replica_address import view_table_name

    return {
        view_build_id(table.schema_name, table.table_name): view_table_name(
            table.schema_name, table.table_name
        )
        for table in config.tables
        if table.source_id == DERIVED_SOURCE_ID and table.materialize and table.is_bitemporal
    }


def live_landed_tables(config: Any) -> list[Any]:
    """The tables of a demo's configuration a listener lands from a Kafka topic as its messages
    arrive (``live: {strategy: kafka}``): neither a replica nor a view, so neither the template's
    replica record nor its views say when they have landed (REQ-2049, amended 2026-11-03)."""
    kafka = {s.id for s in config.sources if str(getattr(s.type, "value", s.type)) == "kafka"}
    return [
        t
        for t in config.tables
        if t.source_id in kafka
        and t.live is not None
        and t.live.strategy == "kafka"
        and t.live.kafka is not None
    ]


def _live_topics(config: Any) -> list[tuple[Any, Any, str]]:
    """Each live-landed table with its source and its topic."""
    sources = {s.id: s for s in config.sources}
    return [(t, sources[t.source_id], t.live.kafka.topic) for t in live_landed_tables(config)]


async def continue_live_landing(template_org: str, org_id: str, config: Any) -> None:
    """Record where the template's listener stopped on each live-landed table's topic as where the
    sandbox ``org_id``'s landing of it stopped (kafka.landed_offsets): the sandbox's listener
    starts there, over the template's landed rows its open copies next. Taken before they are
    copied, so a message landed in between is read again and upserted by key, never missed."""
    from provisa.events.push_wiring import kafka_bootstrap, listener_group
    from provisa.kafka import landed_offsets
    from provisa.kafka.security import KafkaSecurity

    for _table, source, topic in _live_topics(config):
        await landed_offsets.carry(
            kafka_bootstrap(source),
            listener_group(template_org, None, source.id),
            landed_offsets.landed_group_of(org_id, None, source.id),
            topic,
            security=KafkaSecurity.of_source(source),  # REQ-147
        )


#: How long a live-landing template waits for the demo stores' Kafka to accept a bootstrap with
#: every partition led before its preparation fails (REQ-2006, amended 2026-11-30 in 823f4da12e):
#: on cloud-dev the streaming template failed on the first refused bootstrap while the broker was
#: still starting after the sandbox stack was recreated, and was healthy minutes later.
KAFKA_SERVED_WAIT_S = 120.0
#: How often it asks again meanwhile.
KAFKA_SERVED_POLL_S = 2.0


async def live_topic_ends(config: Any) -> dict[str, dict[int, int]]:
    """Where each live-landed table's topic ends now, by partition: what a template being prepared
    lands to before it is ready. Each is read once the source's Kafka serves the topic, within
    :data:`KAFKA_SERVED_WAIT_S`."""
    from provisa.events.push_wiring import kafka_bootstrap
    from provisa.kafka.security import KafkaSecurity

    return {
        topic: {
            tp.partition: offset
            for tp, offset in (
                await _served_end_offsets(
                    kafka_bootstrap(source),
                    topic,
                    KafkaSecurity.of_source(source),  # REQ-147
                )
            ).items()
        }
        for _table, source, topic in _live_topics(config)
    }


async def _served_end_offsets(bootstrap: str, topic: str, security: Any) -> dict[Any, int]:
    """``topic``'s end offsets once its Kafka accepts a bootstrap with every partition led: a
    refused bootstrap or a partition with no leader is asked again every
    :data:`KAFKA_SERVED_POLL_S` until :data:`KAFKA_SERVED_WAIT_S` has passed (REQ-2006, amended
    2026-11-30), then raised with its cause."""
    import asyncio
    import logging
    import time

    from provisa.kafka import landed_offsets

    KafkaConnectionError = landed_offsets.connection_error()

    deadline = time.monotonic() + KAFKA_SERVED_WAIT_S
    while True:
        try:
            return await landed_offsets.end_offsets(bootstrap, topic, security=security)
        except (KafkaConnectionError, landed_offsets.TopicNotServed) as not_served:
            if time.monotonic() >= deadline:
                raise
            logging.getLogger(__name__).info(
                "kafka %s does not serve %s yet; asking again: %s", bootstrap, topic, not_served
            )
        await asyncio.sleep(KAFKA_SERVED_POLL_S)


async def live_landing_waits(
    template_org: str, config: Any, ends: dict[str, dict[int, int]]
) -> list[str]:
    """Each live-landed table whose template listener has not yet landed its topic to ``ends``
    (:func:`live_topic_ends`), saying how far it has; empty once every one has."""
    from provisa.events.push_wiring import kafka_bootstrap, listener_group
    from provisa.kafka import landed_offsets
    from provisa.kafka.security import KafkaSecurity

    waits = []
    for table, source, topic in _live_topics(config):
        landed = await landed_offsets.recorded(
            kafka_bootstrap(source),
            listener_group(template_org, None, source.id),
            topic,
            security=KafkaSecurity.of_source(source),  # REQ-147
        )
        for partition, end in sorted(ends.get(topic, {}).items()):
            if landed.get(partition, 0) < end:
                waits.append(
                    f"{table.source_id}.{table.schema_name}.{table.table_name}: landed to "
                    f"{landed.get(partition, 0)} of {end} on partition {partition}"
                )
    return waits


def _refreshes_path(demo_directory: Path) -> Path:
    return demo_directory / SEED_DIR / REFRESHES_STORE


def land_refreshes(demo_directory: Path, org_id: str) -> int:
    """Land the demo's carried refresh records (REQ-862) as ``org_id``'s, where its views' history
    has just been copied; how many. A bundle built before they were carried has none. A demo in
    regions carries them in each region's seed (demo_region_seed.land_refreshes)."""
    from provisa.api import demo_region_seed

    if demo_region_seed.regional():
        return demo_region_seed.land_refreshes(demo_directory, org_id)
    return land_refresh_file(_refreshes_path(demo_directory), org_id)


def land_refresh_file(path: Path, org_id: str) -> int:
    """Land the refresh records carried in ``path`` as ``org_id``'s in this process's telemetry
    folder, which its ops view reads (REQ-862); how many. A bundle built before they were carried
    has no such file, and lands none."""
    import pyarrow.parquet as pq

    from provisa.observability import native_traces

    if not path.exists():
        return 0
    rows = pq.read_table(path).cast(native_traces.TRACES_SCHEMA).to_pylist()
    native_traces.land_records(native_traces.traces_dir(), rows, org_id)
    return len(rows)


def _state_db(org_id: str) -> Any:
    """``org_id``'s STATE handle (REQ-1920), scoped to its schema, with no runtime needed."""
    from provisa.api.admin.orgs_router import _pool
    from provisa.core import process_region
    from provisa.core.database import Database
    from provisa.core.environments import org_schema
    from provisa.core.regions import DEFAULT_REGION

    if process_region.region() != DEFAULT_REGION:
        # A region keeps its replicas' record in a store of its own (REQ-1922): the regions
        # sandbox tier's demos are copied by demo_region_seed, never through this handle.
        raise RuntimeError("a region's demo record is kept in its own store (demo_region_seed)")
    return Database(_pool().engine, name="org-state", search_path=org_schema(org_id), holds="state")


async def definitions(
    model_org: str, keys: list[tuple[str, str, str]], address_org: str
) -> dict[tuple[str, str, str], str]:
    """Each replica's definition as ``address_org``'s convergence computes it -- the convergence's
    own computation (replica_converge.wanted_shapes) over ``model_org``'s model, at
    ``address_org``'s replica address. A table whose definition cannot be computed is refused by
    name: its replica could not be recorded as built for it."""
    from provisa.api.app import ensure_org_runtime
    from provisa.core.request_context import reset_current_org, set_current_org

    await ensure_org_runtime(model_org)
    token = set_current_org(model_org)
    try:
        return await _bound_definitions(model_org, keys, address_org)
    finally:
        reset_current_org(token)


async def _bound_definitions(
    model_org: str, keys: list[tuple[str, str, str]], address_org: str
) -> dict[tuple[str, str, str], str]:
    """:func:`definitions`, with ``model_org``'s runtime built and bound already."""
    from provisa.api.app import state
    from provisa.federation.replica_converge import wanted_shapes

    shapes = await wanted_shapes(state, set(keys), address_org=address_org)
    missing = [".".join(key) for key in keys if key not in shapes]
    if missing:
        raise RuntimeError(f"{model_org} has no buildable definition for {', '.join(missing)}")
    return {key: shapes[key][0] for key in keys}


async def _outgrown(template_org: str, rows: list[dict]) -> list[str]:
    """Which of the template's replicas ``rows`` its own convergence would build again for the model
    as it is (``replica_converge.needs_build``): one is kept through a change its copy still answers,
    and is a sandbox's as it is the template's."""
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.federation.replica_converge import needs_build, wanted_shapes

    token = set_current_org(template_org)
    try:
        shapes = await wanted_shapes(state, {_key(row) for row in rows}, address_org=template_org)
    finally:
        reset_current_org(token)
    return [
        ".".join(_key(row))
        for row in rows
        if needs_build(row["definition_hash"], row["built_columns"], *shapes[_key(row)])
    ]


def _carried(rows: list[dict], own: dict, defined: dict) -> dict:
    """What each of the template's replicas ``rows`` is recorded built from in a sandbox: its
    model's definition at the template's address is ``own``, at the sandbox's ``defined``
    (``replica_converge.carried_definition``)."""
    from provisa.federation.replica_converge import carried_definition

    return {
        key: carried_definition(row["definition_hash"], own[key], defined[key])
        for key, row in ((_key(row), row) for row in rows)
    }


def _as_built(
    rows: list[dict], org_id: str, defined: dict, now: datetime, store: str | None = None
) -> list[dict]:
    built = store_identity(org_id, store)
    return [
        {
            **{field: row[field] for field in _SEED_FIELDS},
            "built_store": built,
            "definition_hash": defined[(row["source_id"], row["schema_name"], row["table_name"])],
            "completed_at": now,
            "build_state": "idle",
        }
        for row in rows
    ]


def _key(row: dict) -> tuple[str, str, str]:
    return (row["source_id"], row["schema_name"], row["table_name"])


async def copy_to_sandbox(template_org: str, org_id: str) -> None:
    """The template's landed replicas, into a sandbox's own store and its own record. Each
    template digest is checked first: a replica not built from the template's model as this
    deployment has it is refused by name rather than handed to a visitor."""
    from provisa.api import demo_region_seed
    from provisa.federation import replica_state
    from provisa.federation.materialize_broker import copy_schema

    if demo_region_seed.regional():
        # REQ-2068: each region's replicas and views, in that region's stores.
        await demo_region_seed.copy_to_sandbox(template_org, org_id)
        return

    await asyncio.to_thread(
        copy_schema,
        _store_path(template_org),
        _replicas_schema(template_org),
        _store_path(org_id),
        _replicas_schema(org_id),
        await asyncio.to_thread(_template_data, template_org),
    )
    async with _state_db(template_org).acquire() as conn:
        rows = await replica_state.completed_rows(conn)
    if not rows:
        # No replica built (a demo whose landed data is its listeners' alone, the streaming demo's
        # orders): no definition to check or record, so the template's runtime is not built for
        # one -- on a template retired with its stores, that build was 37 of an open's 38 s.
        return
    keys = [_key(row) for row in rows]
    own = await definitions(template_org, keys, template_org)
    changed = [row for row in rows if own[_key(row)] != row["definition_hash"]]
    if changed and (outgrown := await _outgrown(template_org, changed)):
        raise RuntimeError(
            f"the {template_org} replica of {', '.join(outgrown)} was not built from the "
            "template's model; the template is landed again at the sandbox tier's next start"
        )
    defined = _carried(rows, own, await definitions(template_org, keys, org_id))
    copied = _as_built(rows, org_id, defined, datetime.now(UTC))
    async with _state_db(org_id).acquire() as conn:
        await replica_state.record_copied(conn, copied)


async def copy_entities_to_sandbox(template_org: str, org_id: str) -> None:
    """The entity tables the template built (REQ-2281: hubs, values, links, edges and what they are
    resolved from), into a sandbox's own store: for a demo that reads nothing from a replica,
    whose other tables there are no copy a sandbox is given. They are the replicas schema's tables
    of the derived source (entities.served) but an entity build's stage tables
    (:func:`_template_data`), and no record is kept of them."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.materialize_broker import copy_schema

    schema = _replicas_schema(template_org)
    store = _store_path(template_org)
    held = await asyncio.to_thread(_template_data, template_org)
    tables = [name for name in held if name.startswith(f"{DERIVED_SOURCE_ID}__")]
    if not tables:
        raise RuntimeError(f"{template_org} holds none of its demo's entities")
    await asyncio.to_thread(
        copy_schema, store, schema, _store_path(org_id), _replicas_schema(org_id), tables
    )


async def carry_entity_view_builds(template_org: str, org_id: str) -> list[dict]:
    """The template's records of the builds of the entity views its model registers (REQ-2281),
    into sandbox ``org_id``'s record, once their stored rows are copied into its store
    (:func:`copy_to_sandbox`, :func:`copy_entities_to_sandbox`). Each entity view is a materialized
    view (entities.served), and a read of its stored rows is answered only when its region's record
    holds when their build completed (query_residency.note_stored_views): copied without the
    record, every read of a sandbox's entities was refused until its own first refresh. The builds
    carried, registered fresh by the sandbox's runtime build (``MVRegistry.carry``); each view
    registered whose build the template's record does not hold is refused by name."""
    from sqlalchemy import select

    from provisa.api.admin.orgs_router import _pool
    from provisa.core.database import Database
    from provisa.core.environments import org_schema
    from provisa.core.schema_org import mv_build_state
    from provisa.core.view_builds import view_build_id
    from provisa.entities import views
    from provisa.entities.served import VIEW_SCHEMA, stored_view_of

    model = Database(
        _pool().engine, name="org-model", search_path=org_schema(template_org), holds="model"
    )
    async with model.acquire() as conn:
        held = await views.registered(conn)
    wanted = sorted(
        view_build_id(VIEW_SCHEMA, name)
        for name, row in held.items()
        if not row["retired"] and stored_view_of(row) is not None
    )
    if not wanted:
        raise RuntimeError(f"{template_org} registers none of its demo's entities")
    async with _state_db(template_org).acquire() as conn:
        rows = [
            dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(mv_build_state).where(mv_build_state.c.mv_id.in_(wanted))
                )
            ).fetchall()
        ]
    unbuilt = not_built(wanted, rows)
    if unbuilt:
        raise RuntimeError(
            f"the {template_org} record holds these entity views as not built: {'; '.join(unbuilt)}"
        )
    return await _carry_records(org_id, [b for b in rows if b["status"] == "fresh"])


def not_built(wanted: list[str], rows: list[dict]) -> list[str]:
    """Each of the views ``wanted`` whose build record (``rows``, ``mv_build_state``) does not hold
    it built, with what it holds instead: no record, a build under way and until when its claim
    holds, or the error the last build ended with."""
    by_id = {row["mv_id"]: row for row in rows}
    out = []
    for mv_id in sorted(wanted):
        row = by_id.get(mv_id)
        if row is None:
            out.append(f"{mv_id} (no record)")
        elif row["status"] == "refreshing":
            out.append(f"{mv_id} (refreshing, its claim held until {row['lease_until']})")
        elif row["status"] != "fresh":
            out.append(f"{mv_id} ({row['status']}: {row['last_error']})")
    return out


async def copy_views_to_sandbox(template_org: str, org_id: str, table_of: dict[str, str]) -> None:
    """The template's bitemporal views' append logs (``table_of``, by build id:
    :func:`bitemporal_view_builds`), into a sandbox's own store: the sandbox keeps their history,
    and its first refresh over the demo's unchanged sources appends nothing (REQ-1162). The
    refreshes that built it are landed by the process that serves the sandbox
    (:func:`land_refreshes`, demo_sandbox): under process-per-sandbox this one is its template's,
    whose telemetry folder the sandbox's own process never reads (REQ-862).

    Each log goes with the template's record of the build that wrote it, when that record names a
    finished build's definition, whatever the last refresh of it said (:func:`_log_builds`): a view
    read from its log alone is answered only from rows its region's record says the
    definition of (view_rebuild.settle). A log carried without it was refused by name in every
    sandbox until the sandbox's own first refresh, which for a view reading a live-landed table
    waits on the feed (cloud, 2026-12-18: the provisioning demo's order_margins). The record does
    not mark the view fresh (``MVRegistry.carry``): one reading a live-landed table is refreshed by
    the sandbox's own landing (:func:`built_view_tables`)."""
    from provisa.api import demo_region_seed
    from provisa.federation.materialize_broker import copy_schema

    if demo_region_seed.regional():
        return  # REQ-2068: copied with each region's replicas (copy_to_sandbox)

    copied = set(
        await asyncio.to_thread(
            copy_schema,
            _store_path(template_org),
            _views_schema(template_org),
            _store_path(org_id),
            _views_schema(org_id),
            sorted(table_of.values()),
        )
    )
    logs = [i for i, t in table_of.items() if t in copied]
    if not logs:
        return
    await _carry_records(org_id, await _log_builds(_state_db(template_org), logs))


def built_view_tables(config: Any) -> dict[str, str]:
    """The stored tables, by build id, of a configuration's materialized views that a sandbox can
    be handed built: each one's built rows, by name (a bitemporal view's are its append log,
    :func:`bitemporal_view_tables`).

    A view reading a live-landed table (:func:`live_landed_tables`), itself or through another
    view, is not among them. Its template's rows are as of the template's last landing, and the
    template's listener stops once its preparation is done, so they can be hours behind the topic;
    the sandbox's own listener goes on from where the template's stopped, and each batch it lands
    refreshes the view. Carried, the view would be read from those old rows, fresh, until that
    first refresh. Left out, it is read through its SQL from the sandbox's landing until then."""
    from provisa.core.models import DERIVED_SOURCE_ID

    from provisa.core.view_builds import view_build_id
    from provisa.federation.replica_address import view_table_name

    follows_stream = views_reading_live_landing(config)
    return {
        view_build_id(table.schema_name, table.table_name): view_table_name(
            table.schema_name, table.table_name
        )
        for table in config.tables
        if table.source_id == DERIVED_SOURCE_ID
        and table.materialize
        and table.table_name not in follows_stream
    }


async def built_library_tables(template_org: str) -> dict[str, str]:
    """The stored tables, by build id, of the template's library tables it holds built (REQ-2282):
    each domain's documents and sections, which its library's documents register and no
    configuration names."""
    from sqlalchemy import select

    from provisa.core.schema_org import mv_build_state
    from provisa.core.view_builds import built_view
    from provisa.federation.replica_address import view_table_name
    from provisa.reference_library.domain_tables import DOCUMENTS, SECTIONS, VIEW_SCHEMA

    async with _state_db(template_org).acquire() as conn:
        ids = (
            (
                await conn.execute_core(
                    select(mv_build_state.c.mv_id).where(mv_build_state.c.status == "fresh")
                )
            )
            .scalars()
            .all()
        )
    out = {}
    for mv_id in ids:
        view = built_view(mv_id)
        if view is None:
            continue
        schema, table = view.split(".", 1)
        if schema == VIEW_SCHEMA and table.startswith((f"{DOCUMENTS}__", f"{SECTIONS}__")):
            out[mv_id] = view_table_name(schema, table)
    return out


def _reads(sql: str, table: Any) -> bool:
    """Whether ``sql`` names ``table`` among what it reads: by its name or alias, under its domain
    or schema where the reference is qualified (``"shop"."orders"``)."""
    from provisa.events.lineage import extract_inputs

    names = {table.table_name, *([table.alias] if table.alias else [])}
    for reference in extract_inputs(sql, "postgres"):
        parts = reference.split(".")
        if parts[-1] in names and (
            len(parts) == 1 or parts[-2] in {table.domain_id, table.schema_name}
        ):
            return True
    return False


def views_reading_live_landing(config: Any) -> set[str]:
    """The table names of ``config``'s views that read a live-landed table, directly or through
    another view."""
    from provisa.core.models import DERIVED_SOURCE_ID

    views = [t for t in config.tables if t.source_id == DERIVED_SOURCE_ID and t.view_sql]
    reached = list(live_landed_tables(config))
    following: set[str] = set()
    while reached:
        read = reached.pop()
        for view in views:
            if view.table_name not in following and _reads(view.view_sql, read):
                following.add(view.table_name)
                reached.append(view)
    return following


async def copy_built_views_to_sandbox(
    template_org: str, org_id: str, table_of: dict[str, str]
) -> list[dict]:
    """The template's built views among ``table_of`` (:func:`built_view_tables`), into a sandbox's
    own store with their build records (``mv_build_state``), before its runtime is built: a view
    the template's record holds as fresh is carried with its rows, so the sandbox's first reads
    are answered from them rather than by expanding the view over its sources (REQ-2006). The
    builds carried, as the sandbox's record now holds them: its runtime build registers each fresh
    (``MVRegistry.carry``)."""
    from provisa.api import demo_region_seed
    from provisa.federation.materialize_broker import copy_schema

    if demo_region_seed.regional():
        return []  # REQ-2068: copied with each region's replicas and records (copy_to_sandbox)

    builds = await _fresh_builds(template_org, list(table_of))
    if not builds:
        return []
    wanted = sorted(table_of[b["mv_id"]] for b in builds)
    copied = await asyncio.to_thread(
        copy_schema,
        _store_path(template_org),
        _views_schema(template_org),
        _store_path(org_id),
        _views_schema(org_id),
        wanted,
    )
    missing = sorted(set(wanted) - set(copied))
    if missing:
        raise RuntimeError(
            f"the {template_org} record holds these views as built, and its store does not hold "
            f"them: {', '.join(missing)}"
        )
    return await _carry_records(org_id, builds)


async def _recorded(state_db: Any, mv_ids: list[str]) -> list[dict]:
    """The records of the builds of ``mv_ids`` (``mv_build_state``) in a template's ``state_db``."""
    from sqlalchemy import select

    from provisa.core.schema_org import mv_build_state

    if not mv_ids:
        return []
    async with state_db.acquire() as conn:
        return [
            dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(mv_build_state).where(mv_build_state.c.mv_id.in_(sorted(mv_ids)))
                )
            ).fetchall()
        ]


async def _fresh_builds(template_org: str, mv_ids: list[str]) -> list[dict]:
    """The template's records of those of ``mv_ids`` it holds as built."""
    if not mv_ids:
        return []
    return [b for b in await _recorded(_state_db(template_org), mv_ids) if b["status"] == "fresh"]


async def unbuilt_logs(state_db: Any, config: Any) -> list[str]:
    """The bitemporal views of a template's configuration no finished build of is recorded in its
    ``state_db``, by build id: their logs, its bundle's, would reach a sandbox with no record of
    what they are of, and every read of them be refused (:func:`copy_views_to_sandbox`)."""
    wanted = bitemporal_view_builds(config)
    built = {b["mv_id"] for b in await _log_builds(state_db, list(wanted))}
    return sorted(set(wanted) - built)


async def _log_builds(state_db: Any, mv_ids: list[str]) -> list[dict]:
    """The template's records of those of ``mv_ids`` whose rows a finished build wrote: held as
    built, or left by a later refresh that wrote nothing (``coordination.names_finished_build``).
    That refresh is the template's, so neither its error nor its being under way is carried: the
    view is stale, and the sandbox's own landing refreshes it."""
    from provisa.mv.coordination import names_finished_build

    return [
        b if b["status"] == "fresh" else {**b, "status": "stale", "last_error": None}
        for b in await _recorded(state_db, mv_ids)
        if b["status"] == "fresh" or names_finished_build(b["materialized_definition_version"])
    ]


async def _carry_records(org_id: str, builds: list[dict]) -> list[dict]:
    """The template's build records ``builds`` into sandbox ``org_id``'s record, as it now holds
    them. No claim on a build travels (the template's writer and lease). Nor does its definition's
    version, which names the template's catalogs: the sandbox's first model gives it its own
    (view_rebuild.settle)."""
    from sqlalchemy import delete, insert

    from provisa.core.schema_org import mv_build_state

    if not builds:
        return []
    carried = [
        {**b, "writer": None, "lease_until": None, "materialized_definition_version": None}
        for b in builds
    ]
    async with _state_db(org_id).acquire() as conn, conn.transaction():
        await conn.execute_core(
            delete(mv_build_state).where(mv_build_state.c.mv_id.in_([b["mv_id"] for b in carried]))
        )
        await conn.execute_core_many(insert(mv_build_state), carried)
    return carried


async def carried_view_builds(org_id: str, mv_ids: list[str]) -> list[dict]:
    """The view builds :func:`copy_built_views_to_sandbox` carried into sandbox ``org_id``, read
    back from its record: what its own process builds its runtime with when the copy was made in
    its template's (REQ-2006, amended 2026-11-30). Each one named is refused by name when its
    record does not hold it."""
    from sqlalchemy import select

    from provisa.core.schema_org import mv_build_state

    if not mv_ids:
        return []
    async with _state_db(org_id).acquire() as conn:
        builds = {
            r._mapping["mv_id"]: dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(mv_build_state).where(mv_build_state.c.mv_id.in_(sorted(mv_ids)))
                )
            ).fetchall()
        }
    missing = sorted(set(mv_ids) - set(builds))
    if missing:
        raise RuntimeError(
            f"the {org_id} record does not hold the views carried into it: {', '.join(missing)}"
        )
    return [builds[mv_id] for mv_id in mv_ids]


def seed_paths(demo_directory: Path) -> tuple[Path, Path]:
    """Where a demo's seed is: its replicas' store and their record."""
    seed = demo_directory / SEED_DIR
    return seed / SEED_STORE, seed / SEED_RECORD


def seed_failure_path(demo_directory: Path) -> Path:
    """Where a bundle build's seeding run says why its template could not be seeded: beside the
    record the build waits for -- this node's region's, on a regions node."""
    from provisa.api import demo_region_seed

    if demo_region_seed.regional():
        return demo_region_seed.seed_dir(demo_directory, demo_region_seed.here()) / "failed"
    return demo_directory / SEED_DIR / "failed"


def views_seed_paths(demo_directory: Path) -> tuple[Path, Path]:
    """Where a demo's bitemporal views' append logs are: their store and their record."""
    seed = demo_directory / SEED_DIR
    return seed / VIEWS_STORE, seed / VIEWS_RECORD


def export_views(org_id: str, demo_directory: Path, tables: list[str]) -> None:
    """Write ``org_id``'s bitemporal views' append logs (``tables``) out beside the demo's seed (the
    bundle build, after its setup). One the org has not built fails the build by name: the bundle
    would serve that view with no history."""
    from provisa.federation.materialize_broker import copy_schema

    store, record = views_seed_paths(demo_directory)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.unlink(missing_ok=True)
    copied = copy_schema(
        _store_path(org_id), _views_schema(org_id), str(store), _VIEWS_SCHEMA, tables
    )
    missing = sorted(set(tables) - set(copied))
    if missing:
        raise RuntimeError(f"these bitemporal views were never built: {', '.join(missing)}")
    # REQ-862: and the records of the refreshes that built them, landed by this process's run.
    from provisa.observability import native_traces

    refreshes = write_refreshes(native_traces.traces_dir(), copied, _refreshes_path(demo_directory))
    record.write_text(
        json.dumps({"schema": _VIEWS_SCHEMA, "tables": copied, "refreshes": refreshes}, indent=2)
        + "\n"
    )


def write_refreshes(traces: str, tables: list[str], path: Path) -> int:
    """Write the refresh records landed under ``traces`` of the views whose append logs are
    ``tables`` to ``path``, replacing what it held (REQ-862): none, no file. How many."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from provisa.observability import native_traces

    refreshes = native_traces.refresh_records(traces, tables)
    path.unlink(missing_ok=True)
    if refreshes:
        pq.write_table(pa.Table.from_pylist(refreshes, schema=native_traces.TRACES_SCHEMA), path)
    return len(refreshes)


def adopt_views(template_org: str, demo_directory: Path) -> bool:
    """Copy the demo's bitemporal views' append logs into the template's store when its bundle
    carries them and the store does not hold them yet. Run within the template's runtime build,
    before its views' refreshes are scheduled, so its first refresh appends to the history rather
    than starting one. Whether they were copied."""
    from provisa.api import demo_region_seed
    from provisa.federation.materialize_broker import copy_schema

    if demo_region_seed.regional():
        return False  # REQ-2068: landed with each region's seed (adopt_seed)

    store, record = views_seed_paths(demo_directory)
    if not record.exists():
        return False
    tables = json.loads(record.read_text())["tables"]
    if set(tables) <= set(_held_rows(template_org, tables, _views_schema(template_org))):
        return False
    copy_schema(
        str(store), _VIEWS_SCHEMA, _store_path(template_org), _views_schema(template_org), tables
    )
    land_refreshes(demo_directory, template_org)  # REQ-862: the refreshes that built it
    return True


async def export_seed(template_org: str, demo_directory: Path) -> None:
    """Write the template's landed replicas out as the demo's seed (the bundle build), once its
    runtime's after-answer pass has run and holding its rebuild lock (build_after_answer.quiesced):
    the pass's entity view builds drop and make their stage tables in the store copied from."""
    from provisa.api import build_after_answer
    from provisa.core.environments import PROD

    async with build_after_answer.quiesced(template_org, PROD):
        await _export_seed(template_org, demo_directory)


async def _export_seed(template_org: str, demo_directory: Path) -> None:
    from provisa.api import demo_region_seed
    from provisa.federation import replica_state
    from provisa.federation.materialize_broker import copy_schema

    if demo_region_seed.regional():
        await demo_region_seed.export_seed(template_org, demo_directory)
        return

    store, record = seed_paths(demo_directory)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.unlink(missing_ok=True)
    tables = await asyncio.to_thread(
        copy_schema,
        _store_path(template_org),
        _replicas_schema(template_org),
        str(store),
        _replicas_schema(template_org),
        await asyncio.to_thread(_template_data, template_org),
    )
    async with _state_db(template_org).acquire() as conn:
        rows = await replica_state.completed_rows(conn)
    record.write_text(
        json.dumps(
            {
                "schema": _replicas_schema(template_org),
                "tables": tables,
                "replicas": [{field: row[field] for field in _SEED_FIELDS} for row in rows],
            },
            indent=2,
            default=str,
        )
        + "\n"
    )


#: A replica's landing (landing) when it is landed.
LANDED = "landed"


def landing(rows: list[dict], built: str, held: dict[str, int]) -> dict[str, str]:
    """Each recorded replica's landing, by table name: LANDED -- recorded as built for the store
    ``built`` identifies, and holding there (``held``: rows by table) the rows its build recorded
    -- or why it is not."""
    from provisa.federation.replica_address import replica_table_name

    out: dict[str, str] = {}
    for r in rows:
        name = replica_table_name(r["source_id"], r["schema_name"], r["table_name"])
        if r["built_store"] != built:
            out[name] = f"recorded as built for store {r['built_store']}, not this one ({built})"
        elif name not in held:
            out[name] = "recorded as built, and not in the store"
        elif held[name] != r["completed_rows"]:
            out[name] = f"holds {held[name]} rows of the {r['completed_rows']} its build recorded"
        else:
            out[name] = LANDED
    return out


async def landing_here(template_org: str) -> dict[str, str]:
    """Each of the template's recorded replicas' landing in THIS deployment's store (landing). A
    table's shape is re-created empty from its record when the runtime is built, so a table that
    is there is not yet one that is landed: a data directory replaced since keeps the records and
    loses the rows."""
    from provisa.api import demo_region_seed
    from provisa.federation import replica_state
    from provisa.federation.replica_address import replica_table_name

    if demo_region_seed.regional():
        return await demo_region_seed.landing_here(template_org)

    async with _state_db(template_org).acquire() as conn:
        rows = await replica_state.completed_rows(conn)
    names = [replica_table_name(r["source_id"], r["schema_name"], r["table_name"]) for r in rows]
    held = await asyncio.to_thread(_held_rows, template_org, names, _replicas_schema(template_org))
    return landing(rows, store_identity(template_org), held)


async def landed_here(template_org: str) -> int:
    """How many of the template's replicas are landed in THIS deployment's store (landing_here)."""
    return sum(1 for state in (await landing_here(template_org)).values() if state == LANDED)


def _held_rows(org_id: str, tables: list[str], schema: str) -> dict[str, int]:
    """The rows each of ``tables`` holds in ``schema`` of ``org_id``'s store; a table not there is
    left out."""
    from provisa.federation.materialize_broker import get_broker

    store = _store_path(org_id)
    if not Path(store).exists():
        return {}
    held = get_broker(store).row_counts(schema)
    return {name: held[name] for name in tables if name in held}


def store_counts(org_id: str) -> dict[str, dict[str, int]]:
    """The rows each replica and each view of ``org_id`` holds in its store file, read without
    its runtime: ``{"replicas": {table: rows}, "views": {table: rows}}``. A store not on disk
    holds none."""
    from provisa.core import org_files

    if not org_files.folder(org_id).is_dir():
        # A node with a fresh disk under a shared control plane: the org's folder, and its store,
        # are not here. A template's readiness check reads none, so it is prepared again here.
        log.warning("%s's folder is not on this node: its store holds nothing here", org_id)
        return {"replicas": {}, "views": {}}
    return store_counts_at(_store_path(org_id), org_id)


def store_counts_at(store: str, org_id: str) -> dict[str, dict[str, int]]:
    """:func:`store_counts` of ``org_id``'s store file at ``store``: read where this process does
    not run the org's node, as the template export reads a stopped tier's data directory
    (provisa.api.demo_template_prepare). A store not on disk holds none."""
    from provisa.federation.materialize_broker import get_broker

    out: dict[str, dict[str, int]] = {"replicas": {}, "views": {}}
    if not Path(store).exists():
        return out
    broker = get_broker(store)
    # Each schema's tables listed and counted in one operation (row_counts): replicas the
    # template does not wait for are still being built beside it, and one swapped in between a
    # listing and its counts took its build table away (release 509).
    for kind, schema in (("replicas", _replicas_schema(org_id)), ("views", _views_schema(org_id))):
        out[kind] = broker.row_counts(schema)
    return out


def adopted_rows(
    rows: list[dict], renamed: dict[tuple[str, str, str], tuple[str, str, str]]
) -> list[dict]:
    """A seed's replica records (``rows``, by the bundle build's names), each naming the table it
    is the replica of on this node: ``renamed`` (demo_templates.seed_identities) gives the tables
    the node's stores name otherwise; every other table, a built-in one included, is named alike."""
    out = []
    for row in rows:
        source_id, schema_name, table_name = renamed.get(_key(row), _key(row))
        out.append(
            {**row, "source_id": source_id, "schema_name": schema_name, "table_name": table_name}
        )
    return out


async def read_live(rows: list[dict]) -> frozenset[tuple[str, str, str]]:
    """Of a seed's replica records ``rows``, the tables the bound template's model reads live from
    their source, keeping no replica of them (replica_routing.read_in_place). A template reads its
    own sources live from the stores the tier's node runs (REQ-2006); a seed may still carry a
    replica of one, built by code that replicated it (an Elasticsearch index before REQ-2487 read
    it live), as a bundle is published some time after the code that opens it lands
    (scripts/demo_image.py stage). Such a replica is not adopted: its table is read live."""
    from provisa.api.app import state
    from provisa.federation.replica_routing import read_in_place

    return await read_in_place(state, {_key(row) for row in rows})


async def adopt_seed(template_org: str, demo_directory: Path) -> bool:
    """Land the template's replicas from the demo's seed, when its bundle carries one: copied into
    the template's store, and recorded as built for it, over anything recorded before. Run within
    the template's runtime build (app._build_org_runtime), before its replica convergence is
    wired, so convergence finds them built and asks for no build -- a build would read a source
    the deployment does not run. Whether there was a seed."""
    from provisa.api import demo_region_seed
    from provisa.api.demo_templates import seed_identities
    from provisa.federation import replica_state
    from provisa.federation.materialize_broker import copy_schema
    from provisa.federation.replica_address import replica_table_name

    if demo_region_seed.regional():
        return await demo_region_seed.adopt_seed(template_org, demo_directory)

    store, record = seed_paths(demo_directory)
    if not record.exists():
        return False
    seed = json.loads(record.read_text())
    renamed = seed_identities(template_org)
    seeded = adopted_rows(seed["replicas"], renamed)
    live = await read_live(seeded)
    dropped = {
        replica_table_name(*_key(was))
        for was, now in zip(seed["replicas"], seeded, strict=True)
        if _key(now) in live
    }
    await asyncio.to_thread(
        copy_schema,
        str(store),
        seed["schema"],
        _store_path(template_org),
        _replicas_schema(template_org),
        [table for table in seed["tables"] if table not in dropped],
        renamed={
            replica_table_name(*was): replica_table_name(*now) for was, now in renamed.items()
        },
    )
    rows = [row for row in seeded if _key(row) not in live]
    keys = [_key(row) for row in rows]
    defined = await _bound_definitions(template_org, keys, template_org)
    adopted = _as_built(rows, template_org, defined, datetime.now(UTC))
    async with _state_db(template_org).acquire() as conn:
        await replica_state.record_adopted(conn, adopted)
    return True
