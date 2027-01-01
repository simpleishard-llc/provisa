# Copyright (c) 2026 Kenneth Stott
# Canary: 9e4b2c17-6a30-4f8d-b1c2-7d05e8a3f614
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A dry run of an apply (REQ-2222, amended 2026-11-09): the whole model build, in a transaction
that is rolled back.

An apply has two halves. The first writes the model store, in one transaction; a dry run runs it
as it is and rolls it back (``config_loader.dry_run_config``). The second builds the runtime from
what was committed, and cannot be run here: it issues engine catalogs, opens pools, installs
triggers on the sources, writes the build's own tables and publishes what every request reads.
None of that can be taken back, so none of it runs. What that half REFUSES a model for can be
judged without it, and is, here: :func:`check_model_build` runs the build's own refusals over the
rolled-back transaction, each from the function the build itself calls, and publishes nothing.
"""

# Requirements: REQ-2222, REQ-194

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select

if TYPE_CHECKING:
    from provisa.core.config_loader import DryRun
    from provisa.core.database import Connection
    from provisa.core.freshness_contract import ContractRight
    from provisa.core.models import ProvisaConfig

#: What an apply does that a dry run does not, because it cannot be rolled back. The report names
#: them: a model that passes a dry run has not exercised these.
NOT_RUN: tuple[str, ...] = (
    "engine catalogs of the sources",
    "source connection pools and enum types",
    "primary keys read from the sources",
    "notify triggers on the sources",
    "landed-table reconcile and replica convergence",
    "per-role schemas, views and class tables",
    "lifecycle wiring, cache purges and the model-changed event",
)


class _TrialState:
    """The application state as the build's refusals read it, with what this config changes laid
    over it. Writes stay here; everything else reads through to the real state."""

    def __init__(self, base: Any, **laid_over: Any) -> None:
        self._base = base
        self.__dict__.update(laid_over)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


async def check_model_build(conn: "Connection", config: "ProvisaConfig | None") -> None:
    """Judge the store as ``conn``'s transaction holds it by the refusals of the schema build
    (``app._rebuild_schemas_impl``): effective names, one name per domain, the domain tree, faked
    columns, commands, the entities' tables and generated relationships (REQ-2281), the names
    table (REQ-194), every metric's compile (REQ-2438), the whole model's context and wire
    descriptor (a relationship field clash, ``ModelNotServable``) and data-quality contracts.
    ``config`` is the configuration an apply lays over the store; None judges the store alone (an
    entity change, REQ-2281). Raises what the build raises; publishes nothing."""
    from provisa.api._ontology_classes import read_class_tables
    from provisa.api.admin._metric_compile import stored_naming_rules
    from provisa.api.admin._metric_views import stored_metrics
    from provisa.api.admin.db_queries import fetch_relationships, fetch_tables
    from provisa.api.app import _load_build_domains, state
    from provisa.api.app_loaders import (
        _check_fakes,
        catalog_name_for_source,
        checker_contract_targets,
        read_tracked_commands,
        role_build_inputs,
        whole_model_context,
    )
    from provisa.api.app_rebuild import compile_model_metrics
    from provisa.api.model_reload import registered_source_rows
    from provisa.api.app_schema_build import (
        _assert_domain_table_unique,
        _build_gql_object_columns,
        _filter_tables_by_schema_cfg,
        _inject_gql_required_args,
        _synthesize_column_metadata,
        org_domain_prefix,
    )
    from provisa.compiler.introspect import introspect_tables
    from provisa.compiler.names_table import build_model_names, clash_policy
    from provisa.compiler.naming import source_to_catalog
    from provisa.core.repositories.relationship import store_effective_names
    from provisa.core.schema_org import domains as domains_t
    from provisa.security import domain_tree
    from provisa.synthetic.datasets import as_generated, synthetic_sources

    await store_effective_names(conn)
    # REQ-2281: the entity views the model now declares, registered in the transaction judged as
    # the build registers them (``entities.views.sync``), so their tables and the relationships
    # they take part in are judged before the change is stored.
    from provisa.entities.views import sync as sync_entity_views

    await sync_entity_views(conn)
    tables = as_generated(await fetch_tables(conn), await synthetic_sources(conn))
    withdrawn_tables = await fetch_tables(conn, withdrawn=True)
    withdrawn_relationships = await fetch_relationships(conn, withdrawn=True)
    registered = [*tables, *withdrawn_tables]
    try:
        _assert_domain_table_unique(tables)
    except RuntimeError as clash:  # the build's own type for it; a refusal of this model here
        raise ValueError(str(clash)) from clash
    relationships = await fetch_relationships(conn)
    parents = domain_tree.parent_map(
        dict(r._mapping)
        for r in (
            await conn.execute_core(select(domains_t.c.id, domains_t.c.parent_domain_id))
        ).fetchall()
    )
    problem = domain_tree.tree_problem(parents)
    if problem is not None:
        raise ValueError(problem)

    allowed = {**state.source_allowed_domains}
    laid_over = [] if config is None else config.sources
    allowed.update({s.id: list(s.allowed_domains) for s in laid_over if s.allowed_domains})
    tables = _filter_tables_by_schema_cfg(
        tables,
        (state.raw_config or {}).get("schema", {}),
        {src: domain_tree.expand(held, parents) for src, held in allowed.items()},
    )
    naming_rules = await stored_naming_rules(conn)
    # REQ-2281: the relationships the entities' groundings and edge declarations generate between
    # the tables and the registered entity views (each a registered table among ``tables``), as
    # the build serves them.
    from provisa.api._entity_tables import entity_relationships

    found, _entities, _declared, _declarations = await entity_relationships(
        conn, relationships, naming_rules, tables
    )
    relationships.extend(found)
    domains = await _load_build_domains(conn)
    sources = await registered_source_rows(conn)
    source_types = {sid: row["type"] for sid, row in sources.items() if row.get("type")}
    source_catalogs = {
        **state.source_catalogs,
        **{
            sid: catalog_name_for_source(state, kind, sid, sources[sid]["federation_hints"])
            for sid, kind in source_types.items()
        },
    }
    hints = {**state.source_federation_hints}
    hints.update({s.id: dict(s.federation_hints) for s in laid_over if s.federation_hints})
    for sid, row in sources.items():
        if row.get("type") == "postgresql":
            sources[sid] = {**row, "database": source_to_catalog(sid)}

    # The write capability of each table must be stamped on its record before the build reads it
    # (app.py does this in the real build; schema_gen directly keys write_ops, write_returns_rows
    # and write_refused_forms — no default). Use merged source types so newly-added sources are
    # covered alongside any that pre-existed only in state.
    from provisa.executor.write_capability import (
        table_write_ops,
        table_write_refused_forms,
        table_write_limit,
        table_write_returns_rows,
    )

    _merged_types = {**state.source_types, **source_types}
    for _t in [*tables, *withdrawn_tables]:
        _stype = None if _t.get("view_sql") else _merged_types.get(_t["source_id"])
        _spath = None if _t.get("view_sql") else sources.get(_t["source_id"], {}).get("path")
        _t["write_ops"] = sorted(
            table_write_ops(_t, _stype, state.federation_engine.engine, source_path=_spath)
        )
        # REQ-2272: a refused write names the kind of table whose format decides its writes;
        # only such a table carries one.
        _limit = table_write_limit(_t, _stype)
        if _limit is not None:
            _t["write_limit"] = _limit
        _t["write_returns_rows"] = table_write_returns_rows(
            _t, _stype, state.federation_engine.engine, source_path=_spath
        )
        _t["write_refused_forms"] = sorted(
            table_write_refused_forms(
                _t, _stype, state.federation_engine.engine, source_path=_spath
            )
        )

    physical = getattr(state, "kafka_table_physical", {})
    column_types = introspect_tables(None, tables, sources)
    remote_sources = getattr(state, "graphql_remote_sources", {})
    _inject_gql_required_args(tables, remote_sources)
    object_columns = _build_gql_object_columns(remote_sources)
    _synthesize_column_metadata(tables, column_types, remote_sources)
    await _check_fakes(conn)
    commands = await read_tracked_commands(conn, tables)
    models = await stored_metrics(conn)
    metrics = [m.model_dump() for m in models.values()]
    classes, _refused_classes = await read_class_tables(conn, tables)
    # REQ-1919: the org's own, with what the configuration being applied declares over it.
    domain_prefix = org_domain_prefix()
    trial: Any = _TrialState(
        state,
        source_types={**state.source_types, **source_types},
        source_catalogs=source_catalogs,
        source_federation_hints=hints,
        tables=tables,
        class_tables={row["id"]: row for row in classes},
        # What only a role's own surface reads is left empty: this build makes none.
        role_build_inputs=role_build_inputs(
            roles=[],
            tables=tables,
            relationships=relationships,
            col_types_converted=column_types,
            naming_rules=naming_rules,
            domains=domains,
            domain_prefix=domain_prefix,
            kafka_physical=physical,
            tracked_functions=commands.functions,
            tracked_webhooks=commands.webhooks,
            gql_object_cols=object_columns,
            rls_rules=[],
            metrics=metrics,
            field_numbers=None,
            withdrawn_tables=withdrawn_tables,  # REQ-1921
            withdrawn_relationships=withdrawn_relationships,
            remote_sources=remote_sources,
        ),
    )
    compile_model_metrics(  # REQ-2438
        trial, models, registered, [*relationships, *withdrawn_relationships]
    )
    model_input, context = whole_model_context(trial, tables, metrics)
    build_model_names(context, model_input, clash_policy(state.settings_overrides))
    # The served wire descriptor is the whole model's (app_loaders._build_and_register_schemas):
    # two names of one type that translate to one gRPC field refuse it (ProtoFieldCollision).
    from provisa.grpc.proto_gen import generate_proto

    generate_proto(model_input)
    trial.view_context = context
    checker_contract_targets(trial, tables)


async def dry_run_configuration(
    config: "ProvisaConfig", *, contract_right: "ContractRight | None" = None
) -> "DryRun":
    """``app_loaders.apply_configuration``, as far as it can be taken back."""
    from provisa.api.app import state
    from provisa.core.config_loader import dry_run_config

    model_db = state.model_db
    assert model_db is not None, "the caller refuses a request with no org bound"

    async def check_build(conn: "Connection") -> None:
        await check_model_build(conn, config)

    async with model_db.acquire() as conn:
        return await dry_run_config(
            config,
            cast("Connection", conn),
            state.federation_engine,
            check_build,
            contract_right=contract_right,
        )
