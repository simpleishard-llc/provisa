# Copyright (c) 2026 Kenneth Stott
# Canary: d39d19cb-b60f-47a7-99f9-f7a9ff529f96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: every place that takes a source's driver or its registry entry, and the version it takes
it for. A new one is added here with the version it passes, or the reason it passes none."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

from provisa.executor.pool import RemoteEntries, RemoteHandles, SourceHandles, SourcePool

_ROOT = Path(__file__).resolve().parents[2] / "provisa"

#: The version of a statement's own plan, or of the model its work is governed by.
_PLAN, _GOVERNING, _GIVEN = "self.sources_read", "sources_of(state)", "versions"


#: Each place a statement's driver is taken: by the version of the model it was compiled under.
_TAKEN_FOR = {
    ("api/admin/schema_mutation_ops.py", "deploy_view_to_db", _GOVERNING),
    ("api/data/subscribe.py", "_build_fallback_config", _GOVERNING),
    ("api/data/subscribe.py", "_build_mongodb_config", _GOVERNING),
    ("api/data/subscription_sse.py", "_publish", _GOVERNING),
    ("api/data/subscription_sse.py", "generate", _GOVERNING),
    ("core/source_indexes.py", "_read_chosen", _GOVERNING),
    ("events/app_wiring.py", "_scalar", _GOVERNING),
    ("events/source_loader.py", "_load", _GOVERNING),
    ("events/source_loader.py", "replica_source", _GOVERNING),
    ("executor/function_dispatch.py", "_exec_source_procedure", _GOVERNING),
    ("executor/native_sql_command.py", "run", _GOVERNING),
    ("executor/source_operation.py", "_handles", _GOVERNING),
    ("executor/spark_objects.py", "run", _GOVERNING),
    ("federation/delta.py", "apply_sql_delta", _GOVERNING),
    ("federation/delta.py", "source_max_watermark", _GOVERNING),
    ("federation/live_only.py", "read", _GOVERNING),
    ("federation/row_filter.py", "spool_filtered_rows", _GOVERNING),
    ("jdbc_source/table.py", "read", _GOVERNING),
    ("logs/kept.py", "_reader", _GOVERNING),
    ("pgwire/_pipeline.py", "handles", _PLAN),
    ("pgwire/call_rights.py", "_write_calls", _GOVERNING),
    ("pgwire/copy_handler.py", "_insert_rows", _GIVEN),
    ("qdrant/contract.py", "plan", _GOVERNING),
}

#: Each place a source is read as it stands: work of the system or of an admin on the source itself,
#: compiled under no model, whose statements answer no governed read.
_AS_IT_STANDS = {
    ("api/admin/_declared_keys.py", "registration_keys", "registration reads declared keys"),
    ("api/admin/_text_proposal.py", "text_proposal", "registration reads declared lengths"),
    ("api/admin/discovery_schema.py", "_declared_uniques", "registration reads declared keys"),
    ("api/admin/discovery_schema.py", "_get_source_pool", "schema discovery"),
    (
        "api/admin/import_typing.py",
        "type_imported_columns",
        "an import types the columns it left untyped",
    ),
    (
        "api/admin/introspect.py",
        "record_source_definition",
        "registration reads the table's definition",
    ),
    (
        "api/admin/actions_router.py",
        "_as_stored_procedure",
        "registration reads a procedure's parameters",
    ),
    ("core/config_loader.py", "_check_procedures", "a load checks its procedures"),
    ("core/env_deploy.py", "_check_procedures", "a load checks its procedures"),
    ("api/admin/introspect.py", "spark_table_format", "registration reads the table's format"),
    ("api/admin/schema_common.py", "_fire_catalog_indexing", "the catalog index"),
    ("api/admin/schema_mutation.py", "_reindex", "the catalog index"),
    ("api/admin/schema_mutation_ops.py", "register_table", "registration reads declared keys"),
    (
        "api/admin/schema_query.py",
        "_introspect_available_columns",
        "the Sources page lists columns",
    ),
    ("api/admin/schema_query.py", "available_functions", "the Sources page lists routines"),
    ("api/admin/schema_query.py", "available_schemas", "the Sources page lists schemas"),
    ("api/admin/schema_query.py", "_tables_as_listed", "the Sources page lists tables"),
    ("api/admin/table_search_router.py", "_candidates_live", "the Sources page lists tables"),
    ("api/app_loaders.py", "_read_source_enums", "the enum types it declares"),
    ("api/startup_seed.py", "_resolve_pk_from_sources", "the seed reads declared keys"),
    ("api/startup_seed.py", "_track_config_foreign_keys", "the seed reads declared keys"),
    ("discovery/catalog_cache.py", "fetch_schema_columns", "the catalog index"),
    ("discovery/run.py", "perform", "relationship discovery"),
    ("discovery/text_sample.py", "read_sample", "registration samples a text column"),
    ("discovery/text_sample.py", "count_texts", "registration counts texts"),
    ("discovery/text_sample.py", "row_statistic", "registration reads a row statistic"),
}

#: Each place a registry entry is taken for one statement or call that dials what it says.
_ENTRY_FOR = {
    ("api/data/pgwire_write.py", "_source", _GIVEN),
    ("codesource/columns.py", "_prepared", _GIVEN),
    ("codesource/commands.py", "_prepared", _GIVEN),
    ("codesource/direct.py", "read", _GIVEN),
    ("codesource/table.py", "read_each", _GOVERNING),
    ("codesource/writes.py", "_prepared", _GIVEN),
    ("cosmosdb/table.py", "read", _GOVERNING),
    ("elasticsearch/native_table.py", "read", _GOVERNING),
    ("federation/bundled_duckdb.py", "refuse_brotli_on_engine", _GOVERNING),
    ("mongodb/pipeline_command.py", "run_command", _GOVERNING),
    ("mongodb/pipeline_table.py", "read", _GOVERNING),
    ("qdrant/table.py", "read", _GOVERNING),
    ("qdrant/table.py", "read_each", _GOVERNING),
}

_SAYS = "reads what the registry says of a source, and dials none"
_ADMIN = "an admin's work on the source as it stands"
_SYSTEM = "the system's work on the source as it stands, which answers no governed read"
_ATTACHES = "an engine's attach, refused by attach_connection.refuse_moved_on"
_REFUSED_BEFORE_KEPT = (
    "refused by org_runtime.refuse_moved once its rows are read, before any is kept"
)

#: Each place the whole registry is read, and what it does with it.
_REGISTRY_READ = {
    ("api/admin/_logs_source.py", "logs_notes"): _ADMIN,
    ("api/admin/_query_api_registration.py", "_code_manifest"): _ADMIN,
    ("api/admin/_query_api_registration.py", "_persist_quickbooks_table"): _ADMIN,
    ("api/admin/_query_api_registration.py", "preview_cosmos_query"): _ADMIN,
    ("api/admin/_query_api_registration.py", "preview_es_search"): _ADMIN,
    ("api/admin/_query_api_registration.py", "preview_pipeline"): _ADMIN,
    ("api/admin/_query_api_registration.py", "preview_qdrant_search"): _ADMIN,
    ("api/admin/_table_settings.py", "landing_time_refusal"): _ADMIN,
    ("api/admin/_embedding_estimate.py", "embedding_estimate"): _ADMIN,
    ("api/admin/_text_proposal.py", "text_proposal"): _ADMIN,
    ("api/admin/introspect.py", "unattached_source"): _ADMIN,
    ("api/admin/schema_mutation_ops.py", "reprovision_source_after_registration"): _ADMIN,
    ("api/admin/schema_query.py", "_logs_columns"): _ADMIN,
    ("api/admin/security_router.py", "explain_effective_access"): _SAYS,
    ("api/admin/table_read.py", "previewing"): _ADMIN,
    ("api/app_startup.py", "_fields_read_in_place"): _SAYS,
    ("api/data/signal.py", "receive_signal"): _SAYS,
    ("codesource/developer_services.py", "_grant"): _ADMIN,
    ("codesource/discovery.py", "_source"): _ADMIN,
    ("codesource/lifecycle.py", "_sweep_runtime"): _SYSTEM,
    ("codesource/remote_sources.py", "_source"): _ADMIN,
    ("cosmosdb/introspect.py", "_source"): _ADMIN,
    ("events/app_wiring.py", "wire_event_loop"): _SYSTEM,
    ("events/app_wiring.py", "wire_new_poll_jobs"): _SYSTEM,
    ("events/push_wiring.py", "tables_landed_by_key"): _SAYS,
    ("events/push_wiring.py", "wire_push_listeners"): _SYSTEM,
    ("events/row_materialize_lifecycle.py", "reap_expired_rows"): _SAYS,
    ("federation/live_concurrency.py", "live_caps_for_plan"): _SAYS,
    ("federation/model_answers.py", "model_answers"): _SAYS,
    ("federation/native_backend.py", "_attached_runtime"): _ATTACHES,
    ("federation/query_residency.py", "active_row_materialize_tables"): _SAYS,
    ("federation/query_residency.py", "ensure_resident"): _SAYS,
    ("federation/query_residency.py", "ensure_rows_resident"): _REFUSED_BEFORE_KEPT,
    ("federation/query_residency.py", "pushdown_row_materialize"): _REFUSED_BEFORE_KEPT,
    ("federation/row_materialize_cdc.py", "handle_row_materialize_cdc"): _SAYS,
    ("federation/registry_view.py", "read_registry"): _SAYS,
    ("federation/registry_view.py", "registered_source"): "gives one entry, for a version",
    ("federation/replica_builds.py", "_model_row"): _SAYS,
    ("federation/replica_builds.py", "cap"): _SAYS,
    ("federation/replica_builds.py", "request_if_replicated"): _SAYS,
    ("federation/replica_hot.py", "evaluate"): _SAYS,
    ("federation/replica_routing.py", "_model_read"): _SAYS,
    ("federation/row_filter.py", "ensure_filtered_rows_resident"): _REFUSED_BEFORE_KEPT,
    ("federation/runtime.py", "reconcile_landed_tables"): _ATTACHES,
    ("logs/attach.py", "attach"): _ADMIN,
    ("logs/attach.py", "offers"): _ADMIN,
    ("logs/loader.py", "_registered"): _SYSTEM,
    ("mongodb/introspect.py", "_read"): _ADMIN,
    ("mv/readable_inputs.py", "_request_cache_schemas"): _SAYS,
    ("mv/readable_inputs.py", "require_row_level_switch_allowed"): _SAYS,
    ("pgwire/_pipeline.py", "_engine_physical"): _SAYS,
    ("pgwire/_pipeline.py", "_read_document_paths"): _SAYS,
    ("pgwire/_pipeline.py", "propagate_literal_predicates"): _SAYS,
    ("powerbi/discovery.py", "models"): _ADMIN,
    ("qdrant/introspect.py", "_source"): _ADMIN,
    ("scheduler/table_triggers.py", "source_changed"): _SAYS,
}


def _calls() -> Iterator[tuple[str, str, ast.Call]]:
    """Each call in the product, with its module and the function it stands in."""

    def _within(node: ast.AST, where: str) -> Iterator[tuple[str, ast.Call]]:
        for child in ast.iter_child_nodes(node):
            named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            if isinstance(child, ast.Call):
                yield where, child
            yield from _within(child, child.name if named else where)

    for path in sorted(_ROOT.rglob("*.py")):
        module = path.relative_to(_ROOT).as_posix()
        if module == "executor/pool.py":
            continue
        for where, call in _within(ast.parse(path.read_text()), "<module>"):
            yield module, where, call


def _handles(method: str) -> set[tuple[str, str, str]]:
    """Where a source pool hands out its sources by ``method``, and what it is given."""
    found = set()
    for module, where, call in _calls():
        if not (isinstance(call.func, ast.Attribute) and call.func.attr == method):
            continue
        if not ast.unparse(call.func.value).endswith(("source_pools", "pools", "pool")):
            continue
        assert len(call.args) == 1 and not call.keywords, f"{module}: {ast.unparse(call)}"
        found.add((module, where, ast.unparse(call.args[0])))
    return found


def _entries(function: str) -> list[tuple[str, str, ast.Call]]:
    """Where the registry is asked by ``function``."""
    return [
        (module, where, call)
        for module, where, call in _calls()
        if ast.unparse(call.func).split(".")[-1] == function
    ]


def test_each_driver_is_taken_for_the_version_of_its_statements_model() -> None:
    assert _handles("of") == _TAKEN_FOR


def test_each_source_read_as_it_stands_says_why() -> None:
    assert {(m, w, ast.literal_eval(reason)) for m, w, reason in _handles("now")} == _AS_IT_STANDS


def test_each_registry_entry_is_taken_for_a_version() -> None:
    taken = {(m, w, ast.unparse(call.args[2])) for m, w, call in _entries("registered_source")}
    assert taken == _ENTRY_FOR


def test_a_code_function_is_prepared_under_no_model_for_an_admin_alone() -> None:
    under_none = {
        (m, w)
        for m, w, call in _entries("_prepared")
        if m.startswith("codesource/") and ast.unparse(call.args[-1]) == "None"
    }
    assert under_none == {
        ("codesource/columns.py", "offered"),
        ("codesource/columns.py", "registration"),
        ("codesource/commands.py", "offered"),
        ("codesource/commands.py", "registration"),
        ("codesource/commands.py", "change_of"),
    }


def test_each_read_of_the_whole_registry_is_known() -> None:
    assert {(m, w) for m, w, _ in _entries("registered_sources")} == set(_REGISTRY_READ)


@pytest.mark.parametrize(
    "takes", ["get", "execute", "execute_reporting_generated", "open_stream", "execute_ddl"]
)
def test_a_pool_itself_hands_out_no_driver(takes: str) -> None:
    assert hasattr(SourceHandles, takes)
    assert not hasattr(SourcePool, takes)


def test_a_driver_is_held_by_its_pool_alone() -> None:
    for path in sorted(_ROOT.rglob("*.py")):
        if path == _ROOT / "executor" / "pool.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            assert not (
                isinstance(node, ast.Attribute) and node.attr in ("_drivers", "_made_at")
            ), f"{path}: a source's driver is taken through SourcePool.of"


# -- a remote's registration: the address a GraphQL, OpenAPI or gRPC source is called at ----------

_REMOTES = ("graphql_remote_sources", "openapi_specs", "grpc_remote_sources")

#: Each place a remote's registration is taken for a call that dials it: by a version.
_REMOTE_TAKEN_FOR = {
    ("api/admin/graphql_remote_router.py", "refresh_graphql_remote_source", _GOVERNING),
    ("api/admin/grpc_remote_router.py", "refresh_grpc_remote_source", _GOVERNING),
    ("api/admin/openapi_router.py", "refresh_openapi_source", _GOVERNING),
    ("api/data/materialization.py", "_called_gql_remote_table", _GOVERNING),
    ("api/data/materialization.py", "_called_grpc_remote_table", _GOVERNING),
    ("events/source_loader.py", "_remote_handles", _GOVERNING),
    ("executor/source_operation.py", "_call_graphql", _GOVERNING),
    ("executor/source_operation.py", "_call_grpc", _GOVERNING),
    ("executor/source_operation.py", "_call_openapi", _GOVERNING),
}

#: Each place a remote is called as its registration stands: an admin's work on the source.
_REMOTE_AS_IT_STANDS = {
    (
        "api/admin/_graphql_table_registration.py",
        "source_offer",
        "what a source offers is read from it",
    ),
    (
        "api/admin/schema_query.py",
        "_introspect_available_columns",
        "the Sources page lists columns",
    ),
}

_OFFERS = "reads what a remote offers (its tables, columns, operations, spec), and dials none"
_HOLDS = "holds or drops a registration, at the version of its source it is made from"
_HANDS = "hands the registrations to where they are taken for a version"

#: Each other place a registration is read, and what it does with it.
_REMOTE_READ = {
    ("api/admin/_graphql_table_registration.py", "held_table"): _OFFERS,
    ("api/admin/_graphql_table_registration.py", "source_offer"): _OFFERS,
    ("api/admin/_graphql_table_registration.py", "stage_registration"): _OFFERS,
    ("api/admin/_graphql_table_registration.py", "stored_key_fetches"): _OFFERS,
    ("api/admin/_graphql_table_registration.py", "sync_detected_relationships"): _OFFERS,
    ("api/admin/_openapi_sample.py", "sample_columns"): _OFFERS,
    ("api/admin/_openapi_table_registration.py", "persist_openapi_endpoint"): _OFFERS,
    ("api/admin/_servicenow_companion.py", "_forget_spec"): _HOLDS,
    ("api/admin/_table_ops.py", "_graphql_columns_for_input"): _OFFERS,
    ("api/admin/_table_ops.py", "_grpc_columns_for_input"): _OFFERS,
    ("api/admin/graphql_remote_router.py", "_save"): _HOLDS,
    ("api/admin/graphql_remote_router.py", "list_graphql_remote_sources"): _OFFERS,
    ("api/admin/graphql_remote_router.py", "refresh_graphql_remote_source"): _OFFERS,
    ("api/admin/grpc_remote_router.py", "_save"): _HOLDS,
    ("api/admin/grpc_remote_router.py", "get_grpc_proto"): _OFFERS,
    ("api/admin/grpc_remote_router.py", "held_key_fetches"): _OFFERS,
    ("api/admin/grpc_remote_router.py", "list_grpc_remote_sources"): _OFFERS,
    ("api/admin/grpc_remote_router.py", "put_grpc_proto"): _OFFERS,
    ("api/admin/grpc_remote_router.py", "refresh_grpc_remote_source"): _OFFERS,
    ("api/admin/introspect.py", "_native_tables_grpc"): _OFFERS,
    ("api/admin/introspect.py", "_native_tables_openapi"): _OFFERS,
    ("api/admin/introspect.py", "specification_columns"): _OFFERS,
    ("api/admin/lineage_router.py", "_native_tables"): _OFFERS,
    ("api/admin/openapi_router.py", "_save"): _HOLDS,
    ("api/admin/openapi_router.py", "get_openapi_spec"): _OFFERS,
    ("api/admin/openapi_router.py", "list_openapi_sources"): _OFFERS,
    ("api/admin/openapi_router.py", "put_openapi_spec"): _HOLDS,
    ("api/admin/openapi_router.py", "refresh_openapi_source"): _OFFERS,
    ("api/admin/schema_helpers.py", "_ensure_openapi_spec"): _HOLDS,
    ("api/admin/schema_helpers.py", "_openapi_operations"): _OFFERS,
    ("api/admin/schema_mutation.py", "_delete_source_row"): _HOLDS,
    ("api/admin/schema_mutation_ops.py", "register_table"): _OFFERS,
    ("api/admin/schema_query.py", "_introspect_available_columns"): _OFFERS,
    ("api/admin/schema_query.py", "_remote_source_columns"): _OFFERS,
    ("api/app.py", "_rebuild_schemas_impl"): _OFFERS,
    ("api/app.py", "graphql_remote_sources"): _HANDS,
    ("api/app.py", "grpc_remote_sources"): _HANDS,
    ("api/app.py", "openapi_specs"): _HANDS,
    ("api/app_loaders.py", "_build_and_register_schemas"): _OFFERS,
    ("api/app_loaders.py", "_load_graphql_remote_sources_from_db"): _HOLDS,
    ("api/app_loaders.py", "_load_grpc_remote_sources_from_db"): _HOLDS,
    ("api/app_loaders.py", "_load_openapi_specs"): _HOLDS,
    ("api/app_startup.py", "_register_graphql_demo"): _HOLDS,
    ("api/apply_dry_run.py", "check_model_build"): _OFFERS,
    ("api/data/endpoint_dev.py", "proto_endpoint"): _OFFERS,
    ("api/data/materialization.py", "_called_gql_remote_table"): _HANDS,
    ("api/data/materialization.py", "_called_grpc_remote_table"): _HANDS,
    ("api/data/materialization.py", "_key_fetch_of"): _OFFERS,
    ("api/data/materialization.py", "_lookup_gql_remote_table"): _OFFERS,
    ("api/data/materialization.py", "_lookup_grpc_remote_table"): _OFFERS,
    ("api/data/materialization.py", "_mat_gql_remote_table"): _OFFERS,
    ("api/data/sdl.py", "_build_domain_schema"): _OFFERS,
    ("api/model_reload.py", "_reconcile_sources"): _HOLDS,
    ("api/org_runtime.py", "registrations"): _HANDS,
    ("api_source/openapi_endpoint.py", "held_key_fetches"): _OFFERS,
    ("api_source/openapi_endpoint.py", "hold_key_fetches"): _OFFERS,
    ("api_source/openapi_endpoint.py", "spec_key_fetches"): _OFFERS,
    ("core/config_loader.py", "_rule_naming"): _OFFERS,
    ("events/app_wiring.py", "build_adapter_loaders"): _OFFERS,
    ("events/source_loader.py", "_load"): _HANDS,
    ("events/source_loader.py", "_request"): _HANDS,
    ("executor/source_operation.py", "_grpc_operations"): _OFFERS,
    ("executor/source_operation.py", "_offered_spec"): _OFFERS,
    ("executor/source_operation.py", "_openapi_operations"): _OFFERS,
    ("executor/source_operation.py", "plain_lists"): _OFFERS,
    ("mv/readable_inputs.py", "_needed_remote_arguments"): _OFFERS,
    ("profiler/run.py", "_relation_columns"): _OFFERS,
}


def _remote_receiver(node: ast.expr) -> bool:
    return ast.unparse(node).endswith(_REMOTES) or ast.unparse(node) == "registrations"


def _remote_takes(method: str) -> set[tuple[str, str, str]]:
    found = set()
    for module, where, call in _calls():
        func = call.func
        if isinstance(func, ast.Attribute) and func.attr == method and _remote_receiver(func.value):
            assert len(call.args) == 1 and not call.keywords, f"{module}: {ast.unparse(call)}"
            found.add((module, where, ast.unparse(call.args[0])))
    return found


def _remote_reads() -> set[tuple[str, str]]:
    """Where a registration is read other than to take it for a call: by attribute, or by name."""
    found = set()
    for path in sorted(_ROOT.rglob("*.py")):
        module = path.relative_to(_ROOT).as_posix()
        if module == "executor/pool.py":
            continue
        tree = ast.parse(path.read_text())
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

        def _where(node: ast.AST) -> str:
            while node in parents:
                node = parents[node]
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    return node.name
            return "<module>"

        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _REMOTES:
                taken = parents.get(node)
                if (
                    isinstance(taken, ast.Attribute)
                    and taken.attr in ("of", "now")
                    and isinstance(parents.get(taken), ast.Call)
                ):
                    continue
                found.add((module, _where(node)))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("getattr", "hasattr")
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in _REMOTES
            ):
                found.add((module, _where(node)))
    return found


def test_each_remote_registration_is_taken_for_the_version_of_its_calls_model() -> None:
    assert _remote_takes("of") == _REMOTE_TAKEN_FOR


def test_each_remote_called_as_it_stands_says_why() -> None:
    called = {(m, w, ast.literal_eval(reason)) for m, w, reason in _remote_takes("now")}
    assert called == _REMOTE_AS_IT_STANDS


def test_each_other_read_of_a_remote_registration_is_known() -> None:
    assert _remote_reads() == set(_REMOTE_READ)


def test_each_runtime_holds_its_registrations_by_version() -> None:
    """A registration is held with the version of its source it was made from, so a call takes
    it only through ``RemoteEntries.of``/``.now``."""
    from provisa.api.org_runtime import OrgRuntime

    runtime = OrgRuntime(org_id="default")
    for kind in _REMOTES:
        assert isinstance(getattr(runtime, kind), RemoteEntries), kind
    assert not hasattr(RemoteEntries, "__setitem__")
    assert hasattr(RemoteHandles, "get")
