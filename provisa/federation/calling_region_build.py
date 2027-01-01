# Copyright (c) 2026 Kenneth Stott
# Canary: 938742c1-23fe-4f70-b824-6feb213b8a7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The replica a calling region reads of a homed table, built in the home region (REQ-1921).

A read of a homed table from another region reads a replica made for that calling region: the
calling region requests it, under its own key, in the home region's state store, and the home
region's coordinator alone builds it. The build is governed as the organisation's administrator
(:mod:`provisa.core.region_admin`) with the CALLING region as its region attribute, so the org's
one set of row and column rules is evaluated for that region: a row the administrator's row rule
does not admit for it is never landed, a column the administrator is not served is not a column
of the replica, and a masked column lands masked. The replica is stored in the home region's
store and read there in place; nothing of it leaves the home region unfiltered.

The rows are read from the source as the table's own build reads them and governed in this
process, batch by batch, by the ONE governance stage (:func:`provisa.compiler.stage2.govern`)
over the batch bound as a relation -- as a region's rows fetched by key are
(``region_rows.admit_rows``). The build therefore always streams: no engine statement copies the
source, no pipeline loads it and no delta is applied, since each of those would land rows the
rules never saw.
"""

# Requirements: REQ-1921, REQ-1922

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from provisa.federation import replica_state
from provisa.federation.replica_state import ReplicaKey

if TYPE_CHECKING:
    import pyarrow as pa

#: The name a batch read from the source is bound under while it is governed.
_RELATION = "calling_region_rows"


class NotHomedHere(RuntimeError):
    """A calling region's replica was asked of a node that is not in the table's home region:
    only the home region's coordinator builds it."""

    code = "replication.calling_region_not_homed_here"

    def __init__(self, table: str, home: str | None, region: str) -> None:
        self.params = {"table": table, "home": home, "region": region}
        where = "names no region" if home is None else f"is homed in region {home!r}"
        super().__init__(
            f"the replica region {region!r} reads of table {table!r} is not built here: the table "
            f"{where}, and only its home region builds a calling region's replica"
        )


class CallingRegionRulesNotEvaluable(RuntimeError):
    """The rules a calling region's replica is built under cannot be judged over the rows read."""

    code = "replication.calling_region_rules_not_evaluable"

    def __init__(self, table: str, region: str, why: str) -> None:
        self.params = {"table": table, "region": region}
        super().__init__(
            f"the replica region {region!r} reads of table {table!r} cannot be built: the "
            f"organisation administrator's rules on it cannot be judged over its rows ({why})"
        )


class CallingRegionSeesNoColumn(RuntimeError):
    """The administrator in the calling region is served no column of the table."""

    code = "replication.calling_region_sees_no_column"

    def __init__(self, table: str, region: str) -> None:
        self.params = {"table": table, "region": region}
        super().__init__(
            f"the replica region {region!r} reads of table {table!r} cannot be built: the "
            "organisation administrator is served none of its columns"
        )


def admin_governance(state: Any) -> Any:
    """The organisation administrator's governance context: the one the query pipeline governs
    that role's statements with (its column grants and masks)."""
    from provisa.api.role_surface import built_surface
    from provisa.core import region_admin
    from provisa.pgwire.governed_plan import role_governance

    return role_governance(
        state, built_surface(state.surfaces[region_admin.ROLE]), region_admin.ROLE
    )


@dataclass(frozen=True)
class CallingRegionRules:
    """The rules a calling region's replica of one table is built under: the columns it lands
    (name, IR type) and the DuckDB statement that governs a batch of the source's rows."""

    table: str
    region: str
    columns: list[tuple[str, str]]
    statement: str

    def admit(self, batch: "pa.RecordBatch") -> "pa.Table":
        """The rows of ``batch`` the calling region may see, with the columns and masks it is
        served."""
        import pyarrow as pa

        from provisa.federation.duckdb_backend import LocalEvaluationFailed, evaluate_over_arrow

        try:
            governed = evaluate_over_arrow(
                self.statement, _RELATION, pa.Table.from_batches([batch])
            )
        except LocalEvaluationFailed as exc:
            raise CallingRegionRulesNotEvaluable(self.table, self.region, str(exc)) from exc
        names = [name for name, _ in self.columns]
        # Each landed column keeps the type it was read with: the store's table is declared from
        # the table's own column types. A mask that changes a column's type fails here, by name.
        return governed.cast(pa.schema([batch.schema.field(name) for name in names]))


def served_columns(state: Any, table: Any, columns: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Those of ``columns`` the organisation administrator is served of ``table``: what a calling
    region's replica of it lands, and what a read there finds it by."""
    served = admin_governance(state).visible_columns.get(table.id)
    return [(name, ir) for name, ir in columns if served is None or name in served]


def rules_for(
    state: Any, table: Any, region: str, columns: list[tuple[str, str]]
) -> CallingRegionRules:
    """The rules the replica ``region`` reads of ``table`` (read with ``columns``) is built
    under: the administrator's row rule, column grants and masks, with ``region`` as the region
    attribute (``region_admin.session_vars``)."""
    import sqlglot.expressions as exp

    from provisa.compiler.stage2 import GovernanceContext, govern
    from provisa.core import region_admin
    from provisa.pgwire._pipeline import resolve_settings

    admin = admin_governance(state)
    tid = table.id
    names = [name for name, _ in columns]
    landed = served_columns(state, table, columns)
    if not landed:
        raise CallingRegionSeesNoColumn(table.table_name, region)
    gov = GovernanceContext(role_id=region_admin.ROLE)
    gov.table_map[_RELATION] = tid
    gov.all_columns[tid] = [(name, "varchar") for name in names]
    gov.visible_columns[tid] = frozenset(name for name, _ in landed)
    gov.masking_rules = {
        key: rule for key, rule in admin.masking_rules.items() if key[0] == tid and key[1] in names
    }
    rule = region_admin.row_rule(state, table)
    if rule is not None:
        gov.rls_rules[tid] = rule
    read = exp.select(*(exp.column(name, quoted=True) for name, _ in landed)).from_(
        exp.table_(_RELATION, quoted=True)
    )
    governed = resolve_settings(govern(read, gov), region_admin.session_vars(state, region=region))
    # REQ-913: governed as a tree, written once for DuckDB, which evaluates it over each batch.
    return CallingRegionRules(table.table_name, region, landed, governed.sql(dialect="duckdb"))


class GovernedRows:
    """A source table's reader whose batches are governed for a calling region. It is never
    declared engine-reachable: the engine's own copy would land rows the rules never saw."""

    def __init__(self, reader: Any, rules: CallingRegionRules) -> None:
        from provisa.federation.data_replicator import SourceCaps, SourceRead

        self._reader = reader
        self._rules = rules
        self.caps = SourceCaps(reader.caps.reads - {SourceRead.ENGINE_REACHABLE})

    async def batches(self, batch_rows: int) -> Any:
        import asyncio

        async for batch in self._reader.batches(batch_rows):
            governed = await asyncio.to_thread(self._rules.admit, batch)
            for out in governed.to_batches():
                yield out


def require_homed_here(table: Any, region: str) -> None:
    """Refuse a build of the replica ``region`` reads of ``table`` unless this node is in the
    table's home region (REQ-1921: the home region's coordinator alone builds it)."""
    from provisa.federation.replica_converge import builds_here, home_region

    home = home_region(table)
    if home is None or not builds_here(home):
        raise NotHomedHere(table.table_name, home, region)


async def build_for_calling_region(state: Any, key: ReplicaKey, progress: Any) -> Any:
    """Build the replica the calling region of ``key`` reads of its homed table, in this (the
    home) region's store: the table's rows read from its source, governed for the calling region
    and streamed into the calling region's own replica address. Returns what the build did."""
    import asyncio

    from provisa.api.model_reload import connect_kept_source
    from provisa.core.source_downloads import refetched
    from provisa.events.app_wiring import build_adapter_loaders, build_keyed_adapter_loaders
    from provisa.api.org_runtime import sources_of
    from provisa.events.land_lock import land_lock
    from provisa.events.source_loader import SourceRowLoader
    from provisa.federation import replica_builds
    from provisa.federation.bundled_duckdb import refuse_brotli_read_by
    from provisa.federation.data_replicator import data_replicator
    from provisa.federation.pgwire_replica import serve_for_build
    from provisa.federation.replica_converge import definition_hash, whole_copy
    from provisa.federation.replica_source import BATCH_ROWS
    from provisa.federation.residency import resolve_landing_args
    from provisa.federation.source_vault import org_vault
    from provisa.federation.store_writer import forget_ensured

    region = replica_state.calling_region(key)
    if region is None:
        raise ValueError(f"replica {'.'.join(key)} is a table's own, not a calling region's")
    read = sources_of(state)  # REQ-1914: as the model this build reads its source by has them
    source, table, sources = await replica_builds._model_row(state, key)
    require_homed_here(table, region)
    await replica_builds.refuse_moved_source(read, source.id)  # before it is connected again
    await refetched(source, table)
    # REQ-2031: the source may be kept, its tables' own replicas all landed, and unconnected.
    await connect_kept_source(state, source.id)
    engine = state.federation_engine
    if not whole_copy(source, table, engine):
        raise replica_builds.NoWholeCopy(key)
    backend = engine.engine.backend
    args = resolve_landing_args(source, table, platform=backend.dialect)
    rules = rules_for(state, table, region, args.columns)
    kept = {name for name, _ in rules.columns}
    landed = replace(
        args, columns=rules.columns, pk_columns=[c for c in args.pk_columns if c in kept]
    )
    address = backend.replica_address(
        state,
        source_id=source.id,
        schema_name=table.schema_name,
        table_name=table.table_name,
        for_region=region,
    )
    definition = definition_hash(
        source, address, landed.columns, landed.pk_columns, landing_filter=args.landing_filter
    )
    async with state.tenant_db.acquire() as conn:
        record = await replica_state.read(conn, key)
    loader = SourceRowLoader(
        engine,
        adapter_loaders=build_adapter_loaders(state, engine),
        keyed_adapter_loaders=build_keyed_adapter_loaders(state, engine),
    )
    async with org_vault(state, sources):
        await asyncio.to_thread(serve_for_build, source)
        await asyncio.to_thread(refuse_brotli_read_by, state.federation_engine.engine, source)
        await replica_builds.refuse_moved_source(read, source.id)  # it may have waited long
        reader = GovernedRows(loader.replica_source(state, source, table, args.columns), rules)
        engine_party = backend.replica_engine(state, source, table, address=address, args=landed)
        target = backend.replica_target(state, address=address, args=landed, engine=engine_party)

        async def still_wanted() -> None:
            # A table deleted, or homed elsewhere, while its build ran: no swap. Nor when its
            # source has moved since it began (REQ-1914).
            _source, now, _sources = await replica_builds._model_row(state, key)
            require_homed_here(now, region)
            await replica_builds.refuse_moved_source(read, source.id)

        job = data_replicator(
            reader,
            target,
            engine_party,
            batch_rows=BATCH_ROWS,
            still_wanted=still_wanted,
            prior_hash=replica_builds._prior_hash(state, record, definition),
            # REQ-926: an empty answer is believed the second time, as for every copy.
            keep_if_empty=not replica_state.believes_no_rows(
                record, replica_builds.store_identity(state)
            ),
        )
        async with state.tenant_db.acquire() as conn:
            await replica_state.record_started(
                conn, key, method=job.method.value, load_kind=target.caps.load.value
            )
        async with land_lock(f"{address.schema}.{address.table}"):
            outcome = await job.run(progress)
        if outcome.changed:
            forget_ensured(address.schema, address.table)
        await replica_builds.confirm_source_stayed(read, source.id)
    if outcome.no_rows_kept:
        return outcome
    return replace(
        outcome,
        definition_hash=definition,
        built_columns=[[name, ir_type] for name, ir_type in landed.columns],
    )
