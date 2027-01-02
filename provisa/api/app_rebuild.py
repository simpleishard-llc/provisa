# Copyright (c) 2026 Kenneth Stott
# Canary: ec26f2f0-1692-470e-b8bc-e0f73538e2cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Post-rebuild state reconciliation for app startup / schema rebuild.

Background API hydration, live-engine reconcile, user-view registration, and
rebuild finalization. Reaches the app state singleton lazily; best-effort steps
go through tolerate_startup_failure.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.schema_org import registered_tables as _registered_tables_t
from provisa.core.schema_org import table_columns as _table_columns_t
from provisa.api.startup_resilience import tolerate_startup_failure
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.view_builds import view_build_id
from provisa.compiler.view_expand import view_key
from provisa.federation.replica_address import view_table_name
from provisa.mv.source_rules import defined_sql, judged_by_their_own, stored_alone
from provisa.mv.view_read import build_of

if TYPE_CHECKING:
    from collections.abc import Mapping

    from provisa.core.database import Connection
    from provisa.core.models import Metric

log = logging.getLogger(__name__)


def compile_view_sql_to_physical(sql: str, ctx) -> str:
    """Compile a view's *semantic* SQL (domain.field / schema.table refs) into a
    catalog-qualified *physical* plan. Normalize first (sqlglot parse) so unquoted
    semantic refs resolve, then catalog-qualify — the exact rewrite the query path
    applies to inline views. Idempotent on already-physical SQL."""
    import sqlglot

    from provisa.compiler import temp_tables
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical

    # REQ-913: admin-rule -- a view's SQL as its administrator wrote it, read once here.
    tree = sqlglot.parse_one(sql, read="postgres")
    # The model's, whoever changed it: no name in it is a session's temporary table (REQ-615).
    with temp_tables.outside_sessions():
        return lowered_to_catalog_physical(tree, ctx).sql(dialect="postgres")


def compile_registry_mvs_to_physical(mv_registry, ctx) -> None:
    """Lower every custom-SQL MV's semantic SQL to a physical plan in place, keeping the plan's
    tree on the view (``MVDefinition.lower``) as its readers' form of it (REQ-913).

    Materialized user-view MVs carry semantic SQL (set in _register_user_views_in_state);
    their refresh executes mv.sql straight at the federation engine, which only knows
    physical catalogs. Without this compile the refresh fails with "schema <domain> does
    not exist". Join-pattern MVs (sql is None) are untouched — they build SQL at refresh.
    The lowering is idempotent on an already-physical plan.
    """
    for mv in mv_registry.all():
        # REQ-2281: an entity view's definition names its inputs and is never run: its build is
        # the entity build (``entities.views``), so it stays as defined.
        if mv.sql and mv.entity_view is None:
            lower_mv_to_physical(mv, ctx)


def _stored_target(state: Any, row: dict) -> tuple[str, str, str]:
    """Where the registered view ``row``'s build stores it: the store the active engine
    materializes into, under the view's one stored name (``view_table_name``); an entity view
    (REQ-2281, amended 2026-12-01) where the entity build writes it (``views.stored_target``)."""
    from provisa.entities.served import stored_view_of
    from provisa.entities.views import stored_target

    entity = stored_view_of(row)
    if entity is not None:
        return stored_target(state, entity)
    catalog, schema = state.federation_engine.materialize_store_target(state.active_org_id)
    return catalog, schema, view_table_name(row["schema_name"], row["table_name"])


def lower_mv_to_physical(mv, ctx) -> None:
    """Lower ``mv``'s SQL to a physical plan in place, keeping the plan's tree on the view
    (``MVDefinition.lower``, REQ-913): its readers read that tree, never its text again.

    One whose names cannot be bound (REQ-2204), or that reads a column whose type at its source has
    changed (REQ-2320), keeps its SQL as written and is reported by name: its build is governed
    from that SQL and refused, and no other view's is."""
    from provisa.compiler import temp_tables
    from provisa.compiler.name_binding import NameNotBound
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical
    from provisa.core.json_refusal import JsonColumnDrift

    try:
        with temp_tables.outside_sessions():
            mv.lower(lowered_to_catalog_physical(mv.tree.copy(), ctx))
    except (NameNotBound, JsonColumnDrift) as unbound:
        log.error("materialized view %r cannot be built as it is defined: %s", mv.name, unbound)


async def _reconcile_live_engine(conn: "Connection") -> None:  # REQ-565, REQ-813
    """Reconcile the bound org's LiveEngine from its persisted per-table live config.

    REQ-1266: each org's prod runtime holds its own engine, so the bound org's engine is the one
    reconciled, from the bound org's model."""
    from provisa.api.app import state
    from provisa.core.request_context import require_current_org
    from provisa.live.reconcile import reconcile_live_engine

    engine = state.live_engine
    assert engine is None or engine.org_id == require_current_org(), (
        "an org's runtime holds that org's live engine"
    )
    await reconcile_live_engine(conn, engine)


async def start_org_live_engine(scheduler: Any) -> None:  # REQ-286, REQ-1266
    """Start the bound org's live-query engine on its prod runtime and reconcile it from its
    model. Prod only: an environment's live config runs once promoted. A runtime that already
    holds one keeps it. REQ-2006: none for the deployment's org on the sandbox tier, which would
    deliver each of its live queries' outputs a second time."""
    from provisa.api.app import state
    from provisa.core.environments import PROD
    from provisa.core.org_ids import runs_jobs_of
    from provisa.core.request_context import current_env, require_current_org
    from provisa.live.engine import LiveEngine

    env = current_env.get()
    if (env is not None and env != PROD) or state.live_engine is not None:
        return
    org_id = require_current_org()
    if not runs_jobs_of(org_id):
        return
    engine = LiveEngine(tenant_db=state.tenant_db, org_id=org_id, scheduler=scheduler)
    await engine.start()
    state.live_engine = engine
    assert state.model_db is not None, "the org's model store is bound with its runtime"
    async with state.model_db.acquire() as conn:
        await _reconcile_live_engine(conn)


async def _landing_names(conn: "Connection") -> tuple[set[str], set[str]]:
    """What a view's definition names to be landed (``mv.view_read.lands_stored_read``): the
    org's column transforms and its code commands."""
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.codesource.commands import CODE_COMMAND
    from provisa.core.command_bindings import binding_name
    from provisa.core.schema_org import tracked_functions as _tracked_functions_t

    # REQ-2131: the org's column transforms, by name: a view applying one is landed (built as
    # a materialized view, declared or not) and read only from its stored table.
    transforms = {
        _r.name
        for _r in (
            await conn.execute_core(
                select(_tracked_functions_t.c.name).where(
                    _tracked_functions_t.c.impl_kind == COLUMN_TRANSFORM
                )
            )
        ).fetchall()
    }
    # REQ-2249: the org's code commands, by the name a statement calls them by: a view whose
    # definition calls one is landed as well, and read only from its stored table.
    code_commands = {
        _name
        for _r in (
            await conn.execute_core(
                select(_tracked_functions_t.c.name, _tracked_functions_t.c.language_bindings).where(
                    _tracked_functions_t.c.impl_kind == CODE_COMMAND
                )
            )
        ).fetchall()
        if (_name := binding_name(dict(_r._mapping), "sql")) is not None
    }
    return transforms, code_commands


def _default_ttl() -> int:
    """How often a stored view declaring no interval is refreshed, in seconds (REQ-199)."""
    from provisa.core import settings_registry  # REQ-1913: an operator setting

    return int(settings_registry.value("materialized_views.default_ttl"))


def _defined_build(state: Any, row: dict) -> dict[str, Any]:
    """What the registered view ``row`` defines of its build, as ``MVDefinition`` takes it: what
    its definition row holds and its registry entry starts from."""
    # The store the ACTIVE engine materializes into (DuckDB attaches its store as ``mat_store``,
    # not ``postgresql``), matching _sync_view_mv.
    catalog, schema, table = _stored_target(state, row)
    return {
        "id": view_build_id(row["schema_name"], row["table_name"]),
        "source_tables": [],
        "target_catalog": catalog,
        "target_schema": schema,
        "target_table": table,
        # REQ-199: MVs without an explicit interval fall back to the configured default TTL.
        "refresh_interval": int(row["mv_refresh_interval"] or _default_ttl()),
        # REQ-1921: a withdrawn view's build is kept, unscheduled.
        "enabled": not row["withdrawn"],
        "sql": defined_sql(row),
    }


def _stated_definition(row: dict) -> dict[str, Any]:
    """What the registered view ``row`` itself states of its definition row. The target, and the
    interval of a view declaring none, are the running process's (its engine, its settings): the
    row is shared by the org's regions and workers, and two that differ would rewrite it in turn,
    each write a model change the other rebuilds on."""
    stated: dict[str, Any] = {
        "source_tables": [],
        "enabled": not row["withdrawn"],
        "custom_sql": defined_sql(row),
    }
    if row["mv_refresh_interval"]:
        stated["refresh_interval"] = int(row["mv_refresh_interval"])
    return stated


async def register_view_definitions(conn: "Connection", state: Any) -> None:
    """Write the definition row (``materialized_views``) of each registered view that is built and
    has none yet, entity and library views among them, and bring each row already held in step
    with its view as it is defined now, still built or not. Run by a schema build before it reads the
    model stamp (REQ-1914): written by the view's first build instead, the row advanced the stamp
    past the one the runtime was just loaded at."""
    from provisa.mv.coordination import defined, redefine, register_definitions
    from provisa.mv.models import MVDefinition

    t = _registered_tables_t.c
    rows = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    t.source_id,
                    t.domain_id,
                    t.schema_name,
                    t.table_name,
                    t.alias,
                    t.view_sql,
                    t.materialize,
                    t.mv_refresh_interval,
                    t.withdrawn,
                ).where(
                    t.source_id == DERIVED_SOURCE_ID,
                    t.view_sql.is_not(None),
                    t.retired.is_(False),
                )
            )
        ).fetchall()
    ]
    if not rows:
        return
    held = await defined(conn)
    absent = []
    for r in rows:
        definition = held.get(view_build_id(r["schema_name"], r["table_name"]))
        if definition is None:
            absent.append(r)
        else:
            await redefine(conn, definition, _stated_definition(r))
    if not absent:
        return
    names = await _landing_names(conn)
    await register_definitions(
        conn,
        [
            MVDefinition(**_defined_build(state, r))
            for r in absent
            if r["materialize"] or stored_alone(r, *names)
        ],
    )


async def store_what_the_build_generates(state: Any) -> None:
    """Write the rows of the model each build derives from the rest of it, before the build reads
    its stamps. One change of the model, whoever runs the build (REQ-1524): a save's or a load's
    scope is joined, and a worker reloading another's change, which has none, opens its own.
    Without one the first row to write is refused, and so is every reload after it."""
    from provisa.core import model_change
    from provisa.core.repositories.relationship import store_effective_names

    async with (
        model_change.scope("what the build generates follows the model"),
        state.model_db.acquire() as conn,
    ):
        await store_effective_names(conn)
        # REQ-2219: each role's defaults and ceiling are rows of the entitlement store, written
        # from the model at each build; one that changed neither appends nothing. Before the stamp
        # read for the same reason: each row appended advances it.
        from provisa.entitlements.store import write_role_rows

        await write_role_rows(conn)
        # REQ-2282: each domain a kept library document relates to owns its documents and
        # sections tables -- registered here, so a domain created or reached by a whole-org
        # document is served as the library now stands. A domain whose last document left keeps
        # its tables, empty, with its stewards' rules.
        from provisa.reference_library.domain_tables import sync as _sync_library_tables

        await _sync_library_tables(conn)
        # REQ-2451: the log a registered source holds is one more of its tables, registered here,
        # so one switched on by a save, a configuration or another worker is served as it stands.
        from provisa.logs.held import sync as _sync_held_logs

        await _sync_held_logs(conn)
        # REQ-2281 (amended 2026-12-01): each entity's hub and values view, and each domain's link
        # and edge view, registered as the model now declares them. Before the stamp read for the
        # same reason: a registration advances it, and a build loaded at the stamp before its own
        # registrations leaves this worker behind the model it stored, refusing to replace the
        # rows of a view the registration redefined (mv.refresh: model_current).
        from provisa.entities.views import sync as _sync_entity_views

        await _sync_entity_views(conn)
        # REQ-1914: each registered view's definition row, with its registration and so before the
        # stamp read: a first build writes only its build row, never the model.
        await register_view_definitions(conn, state)


async def _register_user_views_in_state(
    conn: "Connection", raw_config: dict | None, tables: list[dict], withdrawn_tables: list[dict]
) -> None:
    """Register __derived__ views in mv_registry (REQ-199) or view_sql_map. Non-fatal.
    ``tables`` are the registered table rows this build loaded: what a view inheriting its
    versions is judged against (REQ-2109) -- ``state.tables`` is published only after this.
    ``withdrawn_tables`` are its withdrawn ones: a withdrawn table keeps its version log,
    uncaptured (REQ-1921)."""
    from provisa.api.app import state

    with tolerate_startup_failure("user views for inline expansion") as _registration:
        _transforms, _code_commands = await _landing_names(conn)
        # REQ-1914: built aside and published in one assignment below; requests run while this
        # build reads, and one finding the set empty would expand a stored view's read of its
        # stored table into the statement (V006).
        _stored_reads: set[str] = set()
        # REQ-2282: the stored views a domain owns (its library documents and sections): read from
        # their stored tables, their definitions judged for no reader.
        _owned_reads: set[str] = set()
        # REQ-1922: the views declared materialized that have rules of their own: read from their
        # stored rows, by those alone.
        _own_rules: set[str] = set()
        _ruled_alone = await judged_by_their_own(conn)
        from provisa.entities.served import stored_view_of as _entity_view_of
        from provisa.reference_library.domain_tables import owned_kind

        # The view map and the bitemporal reads are built aside too, from copies, and published in
        # one assignment each: a request on another thread walks the published dicts while this
        # build runs, and a dict changed in place under a walk fails it ("dictionary changed size
        # during iteration").
        _view_map: dict[str, str] = dict(state.view_sql_map)
        _bt_reads: dict = dict(state.bitemporal_view_reads)
        _view_rows = [
            dict(_r._mapping)
            for _r in (
                await conn.execute_core(
                    select(
                        _registered_tables_t.c.id,
                        _registered_tables_t.c.source_id,  # REQ-2282: an owned library view
                        _registered_tables_t.c.domain_id,  # REQ-2282: an owned library view
                        _registered_tables_t.c.schema_name,
                        _registered_tables_t.c.table_name,
                        # REQ-2281: an entity view's hub and values are named by their alias.
                        _registered_tables_t.c.alias,
                        _registered_tables_t.c.view_sql,
                        _registered_tables_t.c.materialize,
                        _registered_tables_t.c.mv_refresh_interval,
                        _registered_tables_t.c.change_signal,
                        _registered_tables_t.c.mv_preprocess,  # REQ-957
                        _registered_tables_t.c.mv_hold_on_failing_checks,  # REQ-2133
                        _registered_tables_t.c.business_key,  # REQ-2109
                        _registered_tables_t.c.valid_time,  # REQ-2109
                        _registered_tables_t.c.recorded_time,  # REQ-2109
                        _registered_tables_t.c.mv_persist,  # REQ-965
                        _registered_tables_t.c.mv_primary_key,  # REQ-970
                        _registered_tables_t.c.mv_incremental,  # REQ-969
                        _registered_tables_t.c.mv_rebuild_every,  # REQ-2249
                        _registered_tables_t.c.mv_calendar,  # REQ-962
                        _registered_tables_t.c.mv_grain,  # REQ-962/1168
                        _registered_tables_t.c.mv_allowed_lateness,  # REQ-961
                        _registered_tables_t.c.mv_expected_events,  # REQ-961
                        _registered_tables_t.c.mv_business_day_grain,  # REQ-962
                        _registered_tables_t.c.region,  # REQ-1921: where the view is built
                        # REQ-1921: withdrawn -- a view is registered for building only once put
                        # back.
                        _registered_tables_t.c.withdrawn,
                    ).where(
                        _registered_tables_t.c.source_id == DERIVED_SOURCE_ID,
                        _registered_tables_t.c.view_sql.is_not(None),
                        # REQ-2248, REQ-1918: a deleted view is retired, not removed; its read
                        # and its build go with it, as a removed view's do.
                        _registered_tables_t.c.retired.is_(False),
                    )
                )
            ).fetchall()
        ]
        # REQ-2133, REQ-1634: the products each view table is a member of, any number.
        from provisa.core.repositories import data_product as _data_product_repo

        _view_products = await _data_product_repo.table_memberships(conn)
        # Each view's declared columns: a snapshot bitemporal view's read compares them.
        _view_columns: dict[int, list[str]] = {}
        for _c in (
            await conn.execute_core(
                select(_table_columns_t.c.table_id, _table_columns_t.c.column_name).where(
                    _table_columns_t.c.table_id.in_([_v["id"] for _v in _view_rows])
                )
            )
        ).fetchall():
            _view_columns.setdefault(_c.table_id, []).append(_c.column_name)
        for _vr in _view_rows:
            # Store the *semantic* view SQL; _compile_view_sqls rewrites it to a physical plan.
            # EVERY user view (materialized or not) goes into view_sql_map: a plain one as its SQL,
            # which the query path expands inline, a materialized one as the read of its stored
            # table, also registered as an MV below. Without the entry its raw source catalog
            # (e.g. __derived__) reaches the engine and fails with "Catalog __derived__ does not
            # exist".
            _semantic_sql = defined_sql(_vr)
            # Keyed by its schema and name: a reference is the view only under its own schema.
            _key = view_key(_vr["schema_name"], _vr["table_name"])
            # REQ-1162, REQ-2109: reconstruct the bitemporal spec from the persisted declaration;
            # a materialized view declaring none may inherit its versions from the one versioned
            # table it groups (None = ordinary).
            _bt_spec = None
            if _vr["business_key"]:
                from provisa.mv.bitemporal import declared_spec

                _bt_spec = declared_spec(
                    list(_vr["business_key"]),
                    _vr["valid_time"],
                    _vr["recorded_time"],
                    _view_columns[_vr["id"]],
                )
            elif _vr.get("materialize"):
                from provisa.mv.bitemporal_inherit import inherited_spec

                _bt_spec = inherited_spec(_semantic_sql, tables)
            if _bt_spec is not None and _vr.get("materialize"):
                # REQ-1163: a bitemporal MV is served from its materialized append log — the read
                # reconstructs CURRENT state (the live view SQL would carry no history). Point the
                # inline-expansion entry at the reconstruction over the physical mv target.
                from provisa.mv.bitemporal import view_read

                _tgt_cat, _tgt_schema = state.federation_engine.materialize_store_target(
                    state.active_org_id
                )
                from provisa.mv.store_sql import store_table

                _mv_table = store_table(
                    _tgt_cat,
                    _tgt_schema,
                    view_table_name(_vr["schema_name"], _vr["table_name"]),
                    catalog_qualified=state.federation_engine.engine.catalog_qualified,
                )
                _view_map[_key] = view_read(_mv_table, _bt_spec).sql(dialect="postgres")
                # REQ-1163: remember (target, spec) so a request-level as-of can overlay an as-of
                # reconstruction over this view's append log at query time.
                _bt_reads[_key] = (_mv_table, _bt_spec)
                if _bt_spec.inherited is not None:
                    # REQ-2064, REQ-2109: it declared none of the times its reads answer.
                    from provisa.mv.bitemporal_inherit import with_inherited_read_columns

                    with_inherited_read_columns(
                        next(t for t in tables if t["id"] == _vr["id"]), _bt_spec
                    )
            elif _vr["id"] in _ruled_alone or stored_alone(_vr, _transforms, _code_commands):
                # REQ-2131, REQ-2249: its outputs exist only in its stored table, so that is what
                # it reads. REQ-1922: a view judged by its own rules is read from its stored rows
                # too; one made before a view had any is its SQL, judged by its sources'.
                from provisa.mv.models import stored_table_ref

                _tgt_cat, _tgt_schema, _tgt_table = _stored_target(state, _vr)
                _stored = stored_table_ref(
                    _tgt_cat,
                    _tgt_schema,
                    _tgt_table,
                    catalog_qualified=state.federation_engine.engine.catalog_qualified,
                )
                _vr["materialize"] = True  # landed, declared or not
                _view_map[_key] = f"SELECT * FROM {_stored}"
                _stored_reads.add(_key)
                if owned_kind(_vr) is not None or _entity_view_of(_vr) is not None:
                    _owned_reads.add(_key)
            else:
                _view_map[_key] = _semantic_sql
            if _vr["id"] in _ruled_alone:
                # REQ-1922: published as a table. One landed for a transform or a code command it
                # applies stays held to its inputs' rules (REQ-2131, REQ-2249).
                _own_rules.add(_key)
            if _vr.get("materialize"):
                from provisa.mv.models import MVDefinition, MVStatus
                from provisa.mv.readable_inputs import read_table_names
                from provisa.core.change_signal import resolve, to_freshness_mode  # REQ-932

                _mv_id = view_build_id(_vr["schema_name"], _vr["table_name"])
                # REQ-932: derive the refresh gate from change_signal. A __derived__ view has no
                # backing source, so resolve falls to the global default. Push signals return None
                # (event-driven, no poll gate) → keep the ttl default until CDC-apply landing exists.
                _sig = resolve(_vr.get("change_signal"), None)
                _fresh = to_freshness_mode(_sig) or "ttl"  # REQ-932: push → ttl until Phase 3
                if owned_kind(_vr) is not None:
                    # REQ-2282: a domain's library table is built whole once, when it is created
                    # (domain_tables.first_builds), and refreshed a document at a time after:
                    # its build has no cadence, so the event loop gives it no poll job.
                    from provisa.reference_library.domain_tables import REFRESH_SIGNAL

                    _fresh = REFRESH_SIGNAL
                _entity = _entity_view_of(_vr)
                _entity_key = None if _entity is None else (_entity.kind, _entity.key)
                _existing = state.mv_registry.get(_mv_id)
                if _existing is None:
                    # A saved view coming back into memory, not a save: registered as it is.
                    # If an input has since stopped being readable (a table switched to
                    # row-level replication) its refresh fails with that reason, shown as the
                    # view's error (provisa/mv/readable_inputs.py) — a rebuild that refused it
                    # here would fail every later change to the org, the one that fixes it too.
                    state.mv_registry.register(
                        MVDefinition(
                            **_defined_build(state, _vr),
                            target_catalog_qualified=(
                                state.federation_engine.engine.catalog_qualified
                            ),
                            semantic_sql=_semantic_sql,  # REQ-1921/1922
                            region=_vr.get("region"),  # REQ-1921
                            view_schema=_vr["schema_name"],
                            view_table=_vr["table_name"],  # REQ-1918: the view it builds
                            entity_view=_entity_key,  # REQ-2281
                            read_tables=read_table_names(_semantic_sql, state.tracked_functions),
                            expose_in_sdl=False,
                            status=MVStatus.STALE,
                            freshness_mode=_fresh,
                            preprocess=_vr.get("mv_preprocess"),  # REQ-957
                            table_id=_vr["id"],  # REQ-2133
                            product_ids=_view_products.get(_vr["id"], []),  # REQ-2133
                            hold_on_failing_checks=bool(_vr["mv_hold_on_failing_checks"]),
                            bitemporal=_bt_spec,  # REQ-1162: survive restart
                            persist=_vr.get("mv_persist") or "replace",  # REQ-965
                            primary_key=list(_vr.get("mv_primary_key") or []),  # REQ-970
                            incremental=bool(_vr.get("mv_incremental")),  # REQ-969
                            rebuild_every=_vr["mv_rebuild_every"],  # REQ-2249
                            calendar=_vr.get("mv_calendar"),  # REQ-962
                            grain=_vr.get("mv_grain"),  # REQ-962/1168
                            allowed_lateness=float(
                                _vr.get("mv_allowed_lateness") or 0.0
                            ),  # REQ-961
                            expected_events=_vr.get("mv_expected_events"),  # REQ-961
                            business_day_grain=bool(_vr.get("mv_business_day_grain")),  # REQ-962
                        )
                    )
                else:
                    # A refresh may run while this rebuild is under way, so the view's SQL is never
                    # left in its semantic form: it is lowered here against the model the previous
                    # build left (this build's model-wide context is made later, by
                    # _build_and_register_schemas), and lowered again against this build's at
                    # _finalize_rebuild_state.
                    if state.view_context is None:
                        raise RuntimeError(
                            f"view {_mv_id} is registered but no model-wide view context exists to "
                            "lower its SQL against"
                        )
                    if not _existing.holds(_key, _semantic_sql):
                        # Its rows were built for this view as it was defined before: they answer
                        # it only once it is built again, whatever its inputs' version says.
                        _existing.last_input_token = None
                        _existing.settled = None
                        if _existing.status == MVStatus.FRESH:
                            _existing.status = MVStatus.STALE
                    _existing.semantic_sql = _semantic_sql  # REQ-1921/1922
                    _existing.sql = _semantic_sql
                    _existing.entity_view = _entity_key  # REQ-2281
                    if _entity_key is None:
                        lower_mv_to_physical(_existing, state.view_context)
                    _existing.enabled = not _vr["withdrawn"]  # REQ-1921
                    _existing.region = _vr.get("region")  # REQ-1921
                    _existing.read_tables = read_table_names(_semantic_sql, state.tracked_functions)
                    _existing.preprocess = _vr.get("mv_preprocess")  # REQ-957
                    _existing.table_id = _vr["id"]  # REQ-2133
                    _existing.product_ids = _view_products.get(_vr["id"], [])  # REQ-2133
                    _existing.hold_on_failing_checks = bool(_vr["mv_hold_on_failing_checks"])
                    _existing.bitemporal = _bt_spec  # REQ-1162
                    _existing.persist = _vr.get("mv_persist") or "replace"  # REQ-965
                    _existing.primary_key = list(_vr.get("mv_primary_key") or [])  # REQ-970
                    _existing.incremental = bool(_vr.get("mv_incremental"))  # REQ-969
                    _existing.rebuild_every = _vr["mv_rebuild_every"]  # REQ-2249
                    _existing.calendar = _vr.get("mv_calendar")  # REQ-962
                    _existing.grain = _vr.get("mv_grain")  # REQ-962/1168
                    _existing.allowed_lateness = float(
                        _vr.get("mv_allowed_lateness") or 0.0
                    )  # REQ-961
                    _existing.expected_events = _vr.get("mv_expected_events")  # REQ-961
                    _existing.business_day_grain = bool(_vr.get("mv_business_day_grain"))  # REQ-962
        # REQ-1921: a view that is withdrawn is offered to no reader, wherever this runs (each
        # region on its reload): no statement expands it. A materialized one stays registered
        # above, with its build DISABLED -- the scheduler and the rewriter skip a disabled build
        # (mv/registry.py), and the reclamation sweep keeps a registered build's stored table
        # (mv/refresh.py, REQ-234) -- so a withdrawn view keeps what it has built, and is built
        # again when its steward previews it (admin/table_read.py) or it is put back. One that is
        # not materialized has no build.
        for _vr in _view_rows:
            if not _vr["withdrawn"]:
                continue
            _key = view_key(_vr["schema_name"], _vr["table_name"])
            _view_map.pop(_key, None)
            _bt_reads.pop(_key, None)
            if not _vr.get("materialize") and build_of(_key, state) is not None:
                state.mv_registry.unregister(view_build_id(_vr["schema_name"], _vr["table_name"]))
        # REQ-1918: a view's read and its build are parts of it. A view deleted leaves neither,
        # and one no longer materialized leaves no build -- a build left reading a view that is
        # gone would fail the org's event wiring on every later change.
        _views = {view_key(_vr["schema_name"], _vr["table_name"]) for _vr in _view_rows}
        _built = {
            view_key(_vr["schema_name"], _vr["table_name"])
            for _vr in _view_rows
            if _vr.get("materialize")
        }
        for _mv in state.mv_registry.all():
            if _mv.view is not None and _mv.view not in _built:
                state.mv_registry.unregister(_mv.id)
        for _name in [n for n in _view_map if n not in _views]:
            _view_map.pop(_name)
            _bt_reads.pop(_name, None)
            _stored_reads.discard(_name)
            _owned_reads.discard(_name)
            _own_rules.discard(_name)
        state.view_sql_map = _view_map
        state.bitemporal_view_reads = _bt_reads
        state.stored_view_reads = _stored_reads
        state.owned_view_reads = _owned_reads  # REQ-2282
        state.own_rules_views = _own_rules  # REQ-1922
        # REQ-2109: a bitemporal table updated in place keeps its versions in a log Provisa
        # captures, an MV of its own refreshed on that MV's interval.
        from provisa.mv.bitemporal_capture import register_logs

        register_logs(state, [*tables, *withdrawn_tables], _default_ttl())
    # Held for the boot's check of the config's views, which names it as the reason a view is
    # missing (mv/readable_inputs.config_table_views).
    state.view_registration_failure = _registration.failure


async def serve_registered_tables(state) -> None:
    """Give each source whose server serves only its registered tables (REQ-1954) the tables now
    registered from it. Where they changed, its server is started again with them and the source
    provisioned on the engine again, so a table just registered is served and one just removed is
    not."""
    from provisa.api.admin.schema_common import restart_source_server
    from provisa.core.secrets import resolve_secrets
    from provisa.federation.jira import form_of
    from provisa.federation.served_tables import (
        SERVES_REGISTERED_TABLES,
        file_glob_specs,
        serve_tables,
    )

    config = state.config
    # A glob table registered through the admin API (the Register Table form's "Or files
    # matching") is a model-store row in state.tables (set by the build before this runs), never
    # in the configuration file's tables.
    glob_specs = file_glob_specs([*config.tables, *state.tables])
    registered = [t if isinstance(t, dict) else vars(t) for t in [*config.tables, *state.tables]]
    for source in _files_sources(state):
        own = [t for t in registered if t["source_id"] == source.id]
        await _unbuild_outside_source(state, source, own)
        await _serve_glob_tables(state, source, glob_specs.get(source.id, []))
    for source in config.sources:
        if source.type.value not in SERVES_REGISTERED_TABLES:
            continue
        own = [t for t in config.tables if t.source_id == source.id]
        import_sets = {t.table_name: t.import_set for t in own if t.import_set}
        # REQ-2069: a Jira source's server is given the forms its tables are.
        forms = [form_of(t) for t in own] if source.type.value == "jira" else []
        if not serve_tables(source.id, [t.table_name for t in own], import_sets, forms):
            continue
        await restart_source_server(source)
        state.federation_engine.register_source(
            source,
            resolve_secrets(source.password, credential=True) if source.password else "",
            catalog_name=state.source_catalogs[source.id],
            # REQ-1914: the stamp the build read the store after, which ``config`` is of.
            made_at=state._active_runtime().sources_at,
        )


def _files_sources(state) -> list:
    """REQ-788: every files source of the build -- the configuration file's, and each created in
    the admin (Sources > New source), which is a ``sources`` row in ``state.runtime_sources``
    (set by the build before this runs) and never one of the configuration's sources."""
    from provisa.core.repositories.source import source_from_row

    configured = {s.id: s for s in state.config.sources if s.type.value == "files"}
    created = [
        source_from_row(row)
        for sid, row in state.runtime_sources.items()
        if sid not in configured and row["type"] == "files"
    ]
    return [*configured.values(), *created]


async def _unbuild_outside_source(state, source, tables: list[dict]) -> None:
    """REQ-788: a replica of a table of a files source that reads a file not inside its source's
    path, by its pattern or through a link, is no copy of the table. A read of the table is refused
    by name where its server is started, but one served from a replica never gets there, and a
    refresh that fails leaves the copy before it answering (REQ-860). Its record is marked as
    holding no replica, so a read asks for a build, which is refused, and a pattern put right is
    built anew. So is one of a source with a folder that cannot be listed, which does not show
    what its tables read; the other sources are built as before."""
    import asyncio

    from provisa.core.secrets import resolve_secrets
    from provisa.federation import replica_state
    from provisa.file_source.files_glob import FileOutsideSourceGlob, require_table_inside

    if not tables:
        return
    path = resolve_secrets(source.path or "")
    if not path:  # a source of mapping.storage_type names no path and takes no file pattern
        return
    refused: dict[str, FileOutsideSourceGlob | OSError] = {}
    for table in tables:
        name, file_glob = table["table_name"], table.get("file_glob")
        try:
            await asyncio.to_thread(require_table_inside, path, name, file_glob)
        except (FileOutsideSourceGlob, OSError) as exc:
            refused[name] = exc
    if not refused or state.tenant_db is None:  # no tenant plane yet: nothing has been built
        return
    async with state.tenant_db.acquire() as conn:
        for record in await replica_state.read_all(conn):
            source_id, _schema, table_name = record.key[:3]
            if source_id != source.id or table_name not in refused or not record.exists:
                continue
            await replica_state.unbuild(conn, record.key)
            logging.getLogger(__name__).error(
                "the replica of %s is not read: %s", ".".join(record.key), refused[table_name]
            )


async def _serve_glob_tables(state, source, specs: list[dict]) -> None:
    """REQ-788: give a files source's server the glob tables now registered from it. Its file
    adapter merges each glob table from every file the glob matches, in the model it is started
    with; a glob table registered after the server started (the source's discovery starts it) is
    not in that model, so a read of it named a relation the server never served. Where the glob
    tables changed, the server is started again with them, and the engine lets go of its attach
    of the source -- a native engine's attach holds the old server's catalog -- so the next read
    attaches the source anew, against the new server."""
    from provisa.api.admin.schema_common import restart_source_server
    from provisa.api.model_reload import record_unattached
    from provisa.core.secrets import resolve_secrets
    from provisa.federation.served_tables import serve_glob_tables
    from provisa.file_source.crawl import InvalidCrawl
    from provisa.file_source.files_glob import FileOutsideSourceGlob
    from provisa.file_source.parquet_brotli import ParquetRefused

    if not serve_glob_tables(source.id, specs):
        return
    await restart_source_server(source)
    catalog = state.source_catalogs[source.id]
    state.federation_engine.drop_source(source.id, catalog_name=catalog)
    try:
        state.federation_engine.register_source(
            source,
            resolve_secrets(source.password, credential=True) if source.password else "",
            catalog_name=catalog,
            # REQ-1914: the stamp the build read the store after, which its rows are of.
            made_at=state._active_runtime().sources_at,
        )
    except (ParquetRefused, InvalidCrawl, FileOutsideSourceGlob) as refused:
        # CVE-2026-111497: one source's file, link or crawl does not stop the build. The source is left with no
        # catalog, said on it as at a save, and a statement on it is refused by the same name.
        log.error("source %r is not attached: %s", source.id, refused)
        record_unattached(state, source.id, str(refused))


def compile_model_metrics(  # REQ-2438
    state: Any,
    metrics: "Mapping[str, Metric]",
    registered: list[dict],
    relationships: list[dict],
) -> None:
    """Compile every metric of the model being built, before the contexts that serve them: one
    that no longer compiles fails the build, naming it, and the model in force stays.

    ``registered``: every registered table, those the build withdraws (REQ-1921) or leaves out of
    its schemas among them -- such a metric is answered again when its table is served."""
    from provisa.compiler.metric_expand import compile_metrics

    compile_metrics(
        metrics,
        [*registered, *state.class_tables.values()],
        relationships,
    )


def lower_view_sql(state: Any) -> None:
    """Lower every view's SQL of the model being built against the model-wide context the build
    made for exactly this (api/app_loaders.py) -- never a role's -- before the model is in force:
    a request reads a view under the masks of the build that gave it its SQL.

    A view whose names cannot be bound (REQ-2204), or that reads a column whose type at its source
    has changed (REQ-2320: one answered from its store too), is reported by name and held as refused
    (``view_expand.RefusedView``): a statement that reads it is refused, and every other is read."""
    from provisa.compiler.view_expand import RefusedView, lowered_view
    from provisa.mv.view_read import build_of

    if not state.contexts:
        return
    ctx = _view_context(state)
    # REQ-1163: a bitemporal view's entry is already a PHYSICAL reconstruction over its append
    # log (view_read over the mv target) — do NOT re-qualify it, or the semantic→physical
    # rewrite mangles the fully-qualified store ref (drops the schema). Only the ordinary
    # semantic view SQL needs compiling.
    # REQ-2131: a view applying a column transform reads its stored table, already physical.
    physical = {*state.bitemporal_view_reads, *state.stored_view_reads}

    def lowered(name: str, sql: str) -> str:
        return lowered_view(name, sql, lambda said: compile_view_sql_to_physical(said, ctx))

    def stored(name: str, read: str) -> str:
        mv = build_of(name, state) if ctx.drifted_columns else None
        if (
            mv is None
            or mv.semantic_sql is None
            or mv.entity_view is not None  # its definition names its inputs and is never run
            or name in state.owned_view_reads  # REQ-2282: Provisa's own, over its system tables
        ):
            return read
        defined = lowered(name, mv.semantic_sql.rstrip().rstrip(";"))
        drifted = isinstance(defined, RefusedView) and defined.drift is not None
        return defined if drifted else read

    state.view_sql_map = {
        name: stored(name, sql) if name in physical else lowered(name, sql)
        for name, sql in state.view_sql_map.items()
    }
    for sql in state.view_sql_map.values():
        if isinstance(sql, RefusedView):
            log.error("%s", sql.why)
    _restate_definitions(state)


def _restate_definitions(state: Any) -> None:
    """Each view's build holds its definition as this model gives it, down through every view it
    reads (:func:`view_read.defined_through`), and every build the versions of the sources it reads
    (REQ-1914): rows built from another are stale, though the view's own SQL is as it was."""
    from provisa.mv.models import MVStatus, sources_digest
    from provisa.mv.view_read import restated, stored_view_sources

    runtime = state._active_runtime()
    runtime.stored_inputs = stored_view_sources(state)
    every = state.mv_registry.all()
    through, sources = restated(every, state)
    for mv in every:
        stated = mv.sources_at
        mv.read_sources = sources[mv.id]
        mv.sources_at = sources_digest(mv.read_sources, runtime.source_versions_now)
        if mv.view is not None and mv.semantic_sql:
            continue  # a view's build: below, with its definition through the views it reads
        # Read after it is set, as below. Rows this process did not build are not judged here.
        moved = stated != mv.sources_at and mv.built is not None
        if moved and mv.status == MVStatus.FRESH and mv.built != mv.definition:
            mv.last_input_token = None
            mv.status = MVStatus.STALE
    builds = [mv for mv in every if mv.view is not None and mv.semantic_sql]
    for mv in builds:
        before, mv.through = mv.through, through[mv.view]
        if before is not None and before != mv.through:
            # Another process may build it as it is defined now before it is defined as it was
            # again: what its rows are of is asked anew (view_rebuild.settle).
            mv.settled = None
        # Read after it is set: a refresh that ends meanwhile marks its rows by the definition it
        # started with (MVRegistry.mark_refreshed), so one of the two sees the change.
        if mv.status != MVStatus.FRESH:
            continue
        if mv.built is None and before is None:
            # REQ-2006: rows carried in with the view, fresh as of its registration: they are of
            # the definition this first model gives it.
            mv.built = mv.settled = mv.definition
        if mv.built != mv.definition:
            mv.last_input_token = None
            mv.status = MVStatus.STALE


def _view_context(state: Any) -> Any:
    if state.view_context is None:
        raise RuntimeError(
            "the schema build compiled role contexts but no model-wide view context: view SQL "
            "cannot be lowered"
        )
    return state.view_context


async def _finalize_rebuild_state(_rebuild_log: logging.Logger) -> None:
    """Reconcile live engine (REQ-565) and compile the materialized views' SQL after a schema
    rebuild."""
    from provisa.api.app import state

    if state.config is not None:
        await serve_registered_tables(state)

    # Re-drive the live poll engine from the now-current DB state so admin edits
    # to per-table live config take effect without a restart (REQ-565).
    if state.live_engine is not None and state.model_db is not None:
        with tolerate_startup_failure("live engine reconcile", exc_info=True):
            async with state.model_db.acquire() as _lc:
                await _reconcile_live_engine(_lc)

    # Lower every materialized view's SQL against the same model-wide context (lower_view_sql).
    if state.contexts:
        compile_registry_mvs_to_physical(state.mv_registry, _view_context(state))
        # A view over a command call reads the tables the call is given (REQ-2249). The commands
        # are loaded after the views are registered, so what each view reads is taken again here.
        from provisa.mv.readable_inputs import read_table_names

        for _mv in state.mv_registry.all():
            if _mv.view_table and _mv.semantic_sql:
                _mv.read_tables = read_table_names(_mv.semantic_sql, state.tracked_functions)
