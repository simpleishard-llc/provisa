# Copyright (c) 2026 Kenneth Stott
# Canary: 6ce0dc34-587c-4adf-bd5e-60e767a084c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
"""Admin GraphQL Mutation type — write-side resolvers for all config entities."""

from __future__ import annotations


import asyncio
import logging
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from provisa.api.admin._platform_guard import is_unsecured_user
from provisa.api.engine_error_names import client_text, client_value
from provisa.api.rebuild_trace import passes_on
from provisa.codesource.languages import ATTACHED_CODE_TYPES
from provisa.compiler.naming import (
    LabelClash,
    SqlAddressTaken,
    apply_convention,
    stored_convention,
)
from typing import TYPE_CHECKING, Any, Optional, cast

from provisa.api.admin.engine_auth import run_admin_maintenance_sql

from provisa.api.admin.jdbc_source_admin import (
    JdbcSourceDetectInput,
    JdbcSourceDetectionType,
)
from provisa.api.admin.odata_source_admin import (
    ODataSourceDetectInput,
    ODataSourceDetectionType,
)
from provisa.api.admin.sap_source_admin import SapServicesInput, SapServiceType
import strawberry
from sqlalchemy import select
from strawberry.types.info import Info as StrawberryInfo

from provisa.core.schema_org import (
    registered_tables,
    relationship_candidates,
    relationships,
    sources,
    tracked_webhooks,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from provisa.api.admin.read_rights import DependentsReader
    from provisa.api.admin.types import AvailableColumnType
    from provisa.core.database import Connection
    from provisa.core.models import RelationKind

from provisa.compiler.sql_types import key_list
from provisa.core.paging import stored_paging
from provisa.security.sensitive import SENSITIVE_DATA
from provisa.core.view_builds import view_build_id
from provisa.api.org_runtime import saved_to_its_end
from provisa.entities.model import EntityRefused
from provisa.mv.source_tags import TagNotCopied, declined_by_column
from provisa.core.repositories import glossary as glossary_repo, rls as rls_repo
from provisa.core.repositories import source as source_repo, table as table_repo
from provisa.core.repositories.integrity import ViewCallsAgent, ViewCallsServer
from provisa.api.admin.capabilities import require_capability, require_right_in_domains
from provisa.security.rights import ALL_DOMAINS, TAG_CURATING_RIGHTS, tag_right
from provisa.api.admin._logs_source import logs_notes
from provisa.api.admin._metric_compile import MetricCheck, metric_refusal, table_save_reads
from provisa.api.admin._retired_objects import restore as restore_retired
from provisa.api.admin._retired_objects import retired_name_result
from provisa.compiler.metric_expand import MetricNotCompiled
from provisa.core.repositories.key_size import KeyColumnUnsized
from provisa.core.repositories.retirement import RetiredNameTaken
from provisa.api.admin.types import (
    SetupQueryOutcome,
    SetupRelationshipsOutcome,
    SetupTablesOutcome,
    CalendarInput,
    ColumnAliasType,
    CompileQueryInput,
    CompileQueryResult,
    ComputedColumnInput,
    DataProductInput,
    DomainInput,
    DqDryRunCheckType,
    DqDryRunType,
    EnforcementType,
    EntityInput,
    FactInput,
    GrantKind,
    KaggleStageResultType,
    MetricInput,
    MutationResult,
    RelationshipInput,
    CodeResolverInput,
    RLSRuleInput,
    WriteGrantInput,
    RoleInput,
    PagingInput,
    RoleTtlInput,
    SourceInput,
    TableInput,
    TableRegistrationOutcome,
    RelationshipOutcome,
    BulkDeleteResult,
    ColumnInput,
    LibraryCitationInput,
    TagAssignmentInput,
    TagInput,
    TagParamValueInput,
)

from provisa.api.admin.schema_helpers import (
    _domain_table_conflict,
    table_domain_refusal,
    _get_pool,
    _rebuild_schemas,
)
from provisa.api.admin._live_mappers import table_model_from_input as _table_model_from_input
from provisa.api.admin._table_settings import (
    TableSaveRefused,
    label_clash_result,
    carried,
    keep_uncarried,
    freshness_command_refusal,
    load_protection_refusal,
    save_carried_paging,
    save_carried_region,
    save_row_rules,
    invalid_replicate as _invalid_replicate,
    naming_refusal,
    role_ttl_refusal,
    right_taken,
    row_rule_refusal,
    rule_naming,
    save_carried_after_store,
    save_naming,
    with_carried_settings,
    write_grant_invalid,
    write_grant_models,
    write_grant_predicates_refusal,
    write_grant_roles_refusal,
)
from provisa.api.admin._landing_ttl import (  # REQ-1907, REQ-826
    SourceTtl,
    TableTtl,
    landing_ttl_refusal,
    replicate_contradiction_refusal,
    row_materialize_save_refusal,
)
from provisa.api.admin._table_ops import _build_columns_for_input, column_field_refusal
from provisa.api.admin._query_api_registration import (  # REQ-2138
    follow_source_edit,
    refresh_sparql_api_source,
    sparql_source_refusal,
)
from provisa.security.masking import MaskConstantNotText, MaskUnreachable
from provisa.api.admin._fake_guard import FakeRefusedSave as _FakeRefusedSave
from provisa.api.admin import schema_mutation_ops as _ops
from provisa.api.admin.materialize_right import REQUEST_QUEUED, RewriteRefused, is_materialize
from provisa.api.admin._text_embeddings import run as _run_embedding
from provisa.api.admin._text_embeddings import set_paused as _set_embedding_paused


from provisa.api.admin._cdc_registry import (  # noqa: E402
    refuse_registry_settings,
    stored_cdc,
)
from provisa.api.admin._row_mappers import (  # noqa: E402
    _federation_hints_from_input,
    _parse_mapping_json,
)
from provisa.api.admin.schema_common import (  # noqa: E402
    check_view_mv,
    _add_source_pool,
    _analyze_source_on_engine,
    _fire_catalog_indexing,
    _drop_source_on_engine,
    _queue_creation_request,
    _rebuild_relationship_input,
    _rebuild_source_input,
    _rebuild_table_input,
    _rebuilt,
    _resolve_admin_context,
    _register_source_on_engine,
    engine_unreachable,
    restart_source_server,
    _remove_view_mv,
    _expand_wikipedia_if_needed,
    _preset_odata_brand_if_needed,
    _preset_wikidata_if_needed,
    google_workspace_refusal,
    excel_hints_refusal,
    files_source_glob_refusal,
    logs_refusal,
    sandbox_destination_refusal,
    download_source_file,
    file_source_path,
    jdbc_source_refusal,
    spark_source_refusal,
    google_workspace_organisation_refusal,
    microsoft_365_organisation_refusal,
    microsoft_365_refusal,
    _stage_kaggle_if_needed,
    _sync_view_mv,
    _view_products,
    _cache_prometheus_label_columns,
    _synthesize_mapping_dsl_tables,
    _upsert_source_with_domains,
    request_payload,
    _another_govdata_source,
    _validate_govdata_api_key,
)


async def _table_unread(info: StrawberryInfo, table_id: int) -> MutationResult | None:
    """A refusal for a table the caller is served no column of, answered as one that does not
    exist (REQ-2152): the right that changes a table's settings does not reach a table its role
    cannot read. None when the caller reads it."""
    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.read_rights import served_columns_of

    scope = catalog_scope(info)
    if scope.whole:
        return None
    pool = await _get_pool()
    async with pool.acquire() as conn:
        served = await served_columns_of(cast("Connection", conn), scope, table_id)
    if served != set():
        return None
    return MutationResult(
        success=False,
        message=f"Table {table_id} not found",
        code="schema.table_not_found",
        params={"table": table_id},
    )


async def _rule_beyond_reads(
    info: StrawberryInfo, input: Any, targets: list[dict]
) -> MutationResult | None:
    """Why a row rule over ``targets`` is refused to a caller who does not read what it names
    (REQ-2152), or None."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import ParseError

    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.read_rights import served_columns_of

    scope = catalog_scope(info)
    if scope.whole:
        return None
    try:
        parsed = sqlglot.parse_one(input.filter_expr)
    except ParseError:
        # A predicate that does not parse names no column to judge: the save's own check, which
        # runs next (validate_rls_predicate), refuses it with the parse reason (REQ-1676).
        return None
    named = {c.name for c in parsed.find_all(exp.Column)}
    pool = await _get_pool()
    async with pool.acquire() as conn:
        for target in targets:
            served = await served_columns_of(cast("Connection", conn), scope, target["id"])
            if served is None:
                continue
            if not served and not input.domain_id:
                return MutationResult(
                    success=False,
                    message=f"Table not registered: {input.table_id}",
                    code="schema.table_not_found",
                    params={"table": input.table_id},
                )
            stored = {c["column_name"] for c in target["columns"]}
            if not (named & stored) <= served:
                reason = "the filter names a column the acting role cannot read"
                return MutationResult(
                    success=False,
                    message=reason,
                    code="schema.rls_rule_invalid",
                    params={"reason": reason},
                )
    return None


async def _create_relationships_as_caller(
    info: StrawberryInfo, inputs: list[RelationshipInput]
) -> list[RelationshipOutcome]:  # REQ-019, REQ-1914
    """Each of ``inputs`` created by createRelationship's body (``_save_relationship_as_caller``:
    the same rights, checks, queued requests, refusals and owners as creating it alone), in
    order, and what each one answered. A refusal raised by its rights check is that
    relationship's answer, as a refusal returned is. The schema is built once, after the last."""
    outcomes: list[RelationshipOutcome] = []
    async with relationships_built_once():
        for input in inputs:
            try:
                result = await _save_relationship_as_caller(info, input, creating=True)
            except PermissionError as refused:
                result = MutationResult(success=False, message=str(refused))
            outcomes.append(RelationshipOutcome(id=input.id, result=result))
    return outcomes


async def _save_relationship_as_caller(
    info: StrawberryInfo,
    input: RelationshipInput,
    *,
    creating: bool,
    proposed_kind: "RelationKind | None" = None,
) -> MutationResult:  # REQ-019, REQ-020, REQ-366, REQ-434
    """Shared body of the createRelationship and updateRelationship mutations. Module-level so
    register_fact can create its dimension links directly — strawberry invokes root mutations
    with self=None, so a self.create_relationship call never works from inside another
    resolver. ``proposed_kind``: see :func:`save_relationship`."""
    from provisa.api.admin.capabilities import has_capability, require_capability

    # REQ-434/366: a user lacking create_relationship queues a request instead of erroring. A
    # request is for a new relationship; changing one needs the right itself.
    if not has_capability(info, "create_relationship"):
        if not creating:
            require_capability(info, "create_relationship")
        return await _queue_creation_request(info, "relationship", input)

    _invalid = _cardinality_problem(input)
    if _invalid is not None:
        return _invalid
    if not creating:
        from provisa.api.admin.code_resolver import held_by_set
        from provisa.core.repositories import relationship as _rel_repo

        _pool_h = await _get_pool()
        async with _pool_h.acquire() as _hconn:
            _stored = await _rel_repo.get(cast("Connection", _hconn), input.id)
        _held = held_by_set(_stored, "relationship", input.id)  # REQ-2249
        if _held is not None:
            return _held
    # REQ-1531: A RELATIONSHIP IS OWNED BY ITS SOURCE. The row is source -> target and the unique
    # constraint is (source_table_id, alias), so the edge hangs off the source side and the source's
    # domain is the one being changed. The target is referenced, not altered — its own RLS and
    # masking still apply when the join is traversed. So the gate asks about the SOURCE domain, and
    # an edge whose target lives elsewhere is recorded but flagged for the other domain to review.
    from provisa.api.admin.capabilities import require_domain, require_right_in_domains

    _pool_g = await _get_pool()
    async with _pool_g.acquire() as _gconn:
        _refusal, _ends = await _relationship_tables(cast("Connection", _gconn), input)
    if _refusal is not None:
        return _refusal
    _src_row, _tgt_row = _ends["source"], _ends.get("target")
    _beyond = await _relationship_beyond_reads(info, input, _src_row, _tgt_row)  # REQ-2152
    if _beyond is not None:
        return _beyond
    try:
        # REQ-1944: the right is exercised in the domains of the roles that carry it -- a caller
        # holding create_relationship in finance and reading sales asks for a sales edge.
        require_right_in_domains(info, "create_relationship", [_src_row["domain_id"]])
        require_domain(info, _src_row["domain_id"])
    except PermissionError:
        if not creating:
            raise
        # REQ-434/1531: out of domain queues a request, the same answer a missing right gets.
        return await _queue_creation_request(info, "relationship", input)
    _cross_domain = _tgt_row is not None and _tgt_row["domain_id"] != _src_row["domain_id"]
    try:
        return await save_relationship(
            input,
            set_by=_writer_id(info),
            changer=_changer(info),
            needs_review=_cross_domain,
            creating=creating,
            proposed_kind=proposed_kind,
        )
    except MetricNotCompiled as refused:  # REQ-2438
        async with (await _get_pool()).acquire() as conn:
            return await metric_refusal(info, cast("Connection", conn), refused)


async def _relationship_beyond_reads(
    info: StrawberryInfo, input: RelationshipInput, source: dict, target: dict | None
) -> MutationResult | None:
    """Why a relationship is refused to a caller who does not read what it joins (REQ-2152), or
    None: an end table it is served no column of is answered as unregistered, and a join column
    it is not served -- whether or not the table has it -- is refused naming none."""
    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.read_rights import served_columns_of

    scope = catalog_scope(info)
    if scope.whole:
        return None
    ends = [("source", input.source_table_id, source, input.source_column)]
    if target is not None:
        ends.append(("target", input.target_table_id, target, input.target_column or ""))
    pool = await _get_pool()
    async with pool.acquire() as conn:
        for end, name, row, columns in ends:
            served = await served_columns_of(cast("Connection", conn), scope, row["id"])
            if served is None:
                continue
            if not served:
                return MutationResult(
                    success=False,
                    message=f"{end.capitalize()} table {name!r} is not registered",
                    code=f"schema.relationship_unknown_{end}",
                    params={"table": name},
                )
            # REQ-1986: a parameter column is given, not read, and carries no grant of its own
            # (provisa.compiler.schema_gen): a role served the table's rows may join on it.
            if not set(key_list(columns)) <= served | await _parameter_columns(conn, row["id"]):
                return MutationResult(
                    success=False,
                    message="a relationship joins only on columns the acting role can read",
                    code="schema.relationship_column_beyond_reads",
                )
    return None


async def _parameter_columns(conn: Any, table_id: int) -> set[str]:
    """The parameter columns (REQ-1986, ``native_filter_type`` set) of table ``table_id``."""
    from sqlalchemy import select

    from provisa.core.schema_org import table_columns

    rows = await conn.execute_core(
        select(table_columns.c.column_name).where(
            table_columns.c.table_id == table_id, table_columns.c.native_filter_type.is_not(None)
        )
    )
    return {str(r.column_name) for r in rows.fetchall()}


async def _relationship_tables(
    conn: "Connection", input: RelationshipInput
) -> "tuple[MutationResult | None, dict[str, dict]]":
    """The relationship's source, target and junction tables by end, each given by its name or
    its id (REQ-2114), or the refusal naming the one that resolves to no table or to more than
    one. A refusal repeats what was given, never the name an id stands for. Checked before any
    write: a refused save stores nothing."""
    from provisa.core.repositories import table as table_repo

    ends = [("source", input.source_table_id)]
    if not input.target_function_name and input.target_table_id:
        ends.append(("target", input.target_table_id))
    if input.via_table:
        ends.append(("junction", input.via_table))
    rows: dict[str, dict] = {}
    for end, name in ends:
        try:
            row = await table_repo.find_named_or_numbered(conn, name)
        except table_repo.AmbiguousTableName as amb:
            return (
                MutationResult(
                    success=False,
                    message=str(amb),
                    code="schema.relationship_ambiguous_table",
                    params={"end": end, "table": name, "sources": ", ".join(amb.sources)},
                ),
                {},
            )
        if row is None:
            return (
                MutationResult(
                    success=False,
                    message=f"{end.capitalize()} table {name!r} is not registered",
                    code=f"schema.relationship_unknown_{end}",
                    params={"table": name},
                ),
                {},
            )
        rows[end] = row
    return None, rows


async def _relationship_id_refusal(
    conn: "Connection", input: RelationshipInput, *, creating: bool
) -> "MutationResult | None":
    """A create makes a new relationship and an update changes one: an id another relationship
    holds, or one no relationship holds, is refused by name."""
    held = (
        await conn.execute_core(
            select(relationships.c.id, relationships.c.retired).where(
                relationships.c.id == input.id
            )
        )
    ).fetchone()
    if held is not None and held.retired:
        # REQ-2248: a retired relationship keeps its id; it is restored, not saved over.
        return retired_name_result(RetiredNameTaken("relationship", input.id))
    if creating and held is not None:
        return MutationResult(
            success=False,
            message=f"Relationship {input.id!r} already exists",
            code="schema.relationship_id_taken",
            params={"relationship": input.id},
        )
    if not creating and held is None:
        return MutationResult(
            success=False,
            message=f"Relationship {input.id!r} not found",
            code="schema.relationship_not_found",
            params={"relationship": input.id},
        )
    return None


async def _same_entity_refusal(
    conn: "Connection", input: RelationshipInput, source: dict, target: dict | None
) -> "MutationResult | None":
    """REQ-2141: a relationship marked same entity, refused by name when it does not join two
    tables one class term grounds, one-to-one on a key of each (repositories/identity.py)."""
    from provisa.core.repositories.identity import same_entity_refusal

    refused = await same_entity_refusal(
        conn,
        relationship=input.id,
        source_table_id=source["id"],
        target_table_id=None if target is None else target["id"],
        source_column=input.source_column,
        target_column=input.target_column or "",
        cardinality=input.cardinality,
        junction=bool(input.via_table) or bool(input.target_function_name),
    )
    if refused is None:
        return None
    return MutationResult(
        success=False, message=refused.message, code=refused.code, params=refused.params
    )


async def _relationship_alias_refusal(
    conn: "Connection", input: RelationshipInput, source_table_id: int
) -> "MutationResult | None":
    """An alias -- the Cypher type or the GraphQL field -- another relationship of the same
    source table already holds, refused by name with the relationship that holds it: one source
    table's relationships are told apart by each. A GraphQL field two relationships shared used
    to drop one of them from the schema."""
    graphql_alias = getattr(input, "graphql_alias", None)
    if graphql_alias:
        shared = (
            await conn.execute_core(
                select(relationships.c.id).where(
                    relationships.c.source_table_id == source_table_id,
                    relationships.c.graphql_alias == graphql_alias,
                    relationships.c.id != input.id,
                )
            )
        ).fetchone()
        if shared is not None:
            return MutationResult(
                success=False,
                message=(
                    f"GraphQL alias {graphql_alias!r} is already the alias of relationship "
                    f"{shared.id!r} from {input.source_table_id!r}"
                ),
                code="schema.relationship_graphql_alias_taken",
                params={
                    "alias": graphql_alias,
                    "table": input.source_table_id,
                    "relationship": shared.id,
                },
            )
    if not input.alias:
        return None
    held = (
        await conn.execute_core(
            select(relationships.c.id, relationships.c.retired).where(
                relationships.c.source_table_id == source_table_id,
                relationships.c.alias == input.alias,
                relationships.c.id != input.id,
            )
        )
    ).fetchone()
    if held is None:
        return None
    if held.retired:  # REQ-2248: a retired relationship's alias stays taken
        return retired_name_result(RetiredNameTaken("relationship", input.alias))
    return MutationResult(
        success=False,
        message=(
            f"Alias {input.alias!r} is already the alias of relationship {held.id!r} from "
            f"{input.source_table_id!r}"
        ),
        code="schema.relationship_alias_taken",
        params={"alias": input.alias, "table": input.source_table_id, "relationship": held.id},
    )


async def _change_product_status(
    info: StrawberryInfo, product_id: str, done: str, change: Any
) -> MutationResult:  # REQ-1634
    """One status action on a data product, in one transaction, by the product's domain's writer;
    a refusal names its code (data_product.status.<code>) and writes nothing."""
    from provisa.api.admin.capabilities import require_capability, require_right_in_domains
    from provisa.core.repositories import data_product as data_product_repo

    require_capability(info, "data_product_rw")
    identity = getattr(info.context["request"].state, "identity", None)
    user_id = getattr(identity, "user_id", None)
    by = None if user_id is None or is_unsecured_user(user_id) else str(user_id)
    pool = await _get_pool()
    async with pool.acquire() as conn:
        conn = cast("Connection", conn)
        stored = await data_product_repo.get(conn, product_id)
        if stored is None:
            return MutationResult(
                success=False,
                message=f"Data product {product_id!r} not found",
                code="schema.data_product_not_found",
                params={"data_product": product_id},
            )
        require_right_in_domains(info, "data_product_rw", {stored["domain_id"]})
        try:
            async with conn.transaction():
                await change(conn, by)
        except data_product_repo.StatusRefused as refused:
            return MutationResult(
                success=False,
                message=str(refused),
                code=f"data_product.status.{refused.code}",
                params={"data_product": product_id, **refused.params},
            )
    return MutationResult(
        success=True,
        message=f"Data product {product_id!r} {done}",
        code=f"data_product.status.{done}",
        params={"data_product": product_id},
    )


def _writer_id(info: StrawberryInfo) -> str | None:
    """The person making the write, for the rows it records; None in dev mode (no identity, which
    the gates read the same way)."""
    from provisa.api.admin.capabilities import _identity_from_info

    user_id = getattr(_identity_from_info(info), "user_id", None)
    return None if user_id is None or is_unsecured_user(user_id) else str(user_id)


def _owner_refusal(refused: Any, kind: str, object_id: str) -> MutationResult:
    """An Owner or Steward field refused by name, nothing written: a person holding no role with
    the kind's capability (``OwnerRefused``), a role not holding it (``OwnerRoleRefused``), or a
    change by someone neither an org admin nor a current holder (``OwnerChangeRefused``)."""
    from provisa.entitlements.owners import OwnerRefused, OwnerRoleRefused

    params: dict[str, str] = {kind: object_id}
    if isinstance(refused, OwnerRefused):
        params[refused.kind.holder] = refused.principal
    elif isinstance(refused, OwnerRoleRefused):
        params["role"] = refused.role_id
    return MutationResult(success=False, message=str(refused), code=refused.code, params=params)


def _metric_edit_refusal(refused: Any) -> MutationResult:
    """An edit or retirement of a metric refused by name, nothing written: the caller is neither
    an org admin nor one of its owners (REQ-2342, ``entitlements.owners.MetricEditRefused``)."""
    params = {"metric": refused.name}
    if refused.user_id is not None:
        params["user"] = refused.user_id
    return MutationResult(success=False, message=str(refused), code=refused.code, params=params)


def _changer(info: StrawberryInfo) -> Any:
    """Who saves an Owner or Steward field, as REQ-2219 (amended 2026-11-23) reads them: the
    person, and whether they are an org admin (org_settings; dev mode holds it, as every gate
    reads dev mode)."""
    from provisa.api.admin.capabilities import has_capability
    from provisa.entitlements.owners import Changer

    return Changer(_writer_id(info), has_capability(info, "org_settings"))


async def _reload_owner_rows(conn: "Connection", people: set[str]) -> None:
    """The runtime's entitlement rows reloaded after an Owner or Steward field wrote them."""
    from provisa.api.app import state
    from provisa.entitlements.owners import reload_owner_rows

    await reload_owner_rows(conn, state, people)


async def _save_data_product(
    info: StrawberryInfo, input: DataProductInput, *, creating: bool
) -> MutationResult:  # REQ-1634
    """A data product saved: a create makes a new one, refusing an id that exists; an update
    changes one, refusing an id that does not. Either refusal names the id and writes nothing."""
    # REQ-1634: creating/deleting a data product is catalog curation, gated on its own
    # write right rather than ORG_SETTINGS — see Capability.DATA_PRODUCT_RW. REQ-2188: the role's
    # U rule, not this gate, says which products it edits (core.model_row_rules).
    from provisa.api.admin.capabilities import require_right_in_domains
    from provisa.core.models import DataProduct as DataProductModel
    from provisa.core.repositories import data_product as data_product_repo
    from provisa.core.repositories import domain as domain_repo

    # No identity is dev mode (the gates above read it the same way): no creator to record.
    creator = _writer_id(info)
    pool = await _get_pool()
    async with pool.acquire() as conn:
        conn = cast("Connection", conn)
        # REQ-1944: the product's domain, and the one it is moved out of when it exists.
        stored = await data_product_repo.get(conn, input.id)
        require_right_in_domains(
            info,
            "data_product_rw",
            {input.domain_id} | ({stored["domain_id"]} if stored is not None else set()),
        )
        if creating and stored is not None:
            return MutationResult(
                success=False,
                message=f"Data product {input.id!r} already exists",
                code="schema.data_product_id_taken",
                params={"data_product": input.id},
            )
        if not creating and stored is None:
            return MutationResult(
                success=False,
                message=f"Data product {input.id!r} not found",
                code="schema.data_product_not_found",
                params={"data_product": input.id},
            )
        if await domain_repo.get(conn, input.domain_id) is None:
            return MutationResult(
                success=False,
                message=f"Domain {input.domain_id!r} not found",
                code="schema.domain_not_found",
                params={"domain": input.domain_id},
            )
        if stored is not None and stored["domain_id"] != input.domain_id:
            # REQ-1634: a member joins only products of its own domain.
            try:
                await data_product_repo.require_members_in_domain(conn, input.id, input.domain_id)
            except data_product_repo.MembershipRefused as refused:
                return MutationResult(
                    success=False,
                    message=str(refused),
                    code=f"data_product.members.{refused.code}",
                    params=refused.params,
                )
        model = DataProductModel(
            id=input.id,
            domain_id=input.domain_id,
            name=input.name,
            team_role=input.team_role or None,
            purpose=input.purpose,
            limitations=input.limitations,
            usage=input.usage,
            version=input.version,
            # REQ-1634 STATUS: the lifecycle changes only by its actions; an edit keeps it.
            **(
                {
                    "status": stored["status"],
                    "status_reason": stored["status_reason"],
                    "retire_on": stored["retire_on"],
                    "successor": stored["successor_id"],
                }
                if stored is not None
                else {}
            ),
            support=input.support,
            support_contact=input.support_contact or None,
            # Absent or null is "no custom properties" (DataProductInput says why).
            custom_properties=({} if input.custom_properties is None else input.custom_properties),
            freshness=input.freshness,  # REQ-2180
            created_by=creator if stored is None else None,  # REQ-2219: set on insert only
        )
        from provisa.entitlements.owners import (
            OwnerChangeRefused,
            OwnerRefused,
            OwnerRoleRefused,
            save_owner_field,
        )

        try:
            async with conn.transaction():
                await data_product_repo.upsert(conn, model)
                if stored is None and creator is not None:
                    # REQ-2219: creating a product grants its creator read-write on it, as an
                    # entitlement.
                    from provisa.api.admin.capabilities import acting_role_of
                    from provisa.entitlements.store import record_product_creator

                    await record_product_creator(
                        conn, creator, acting_role_of(info), input.domain_id, input.id
                    )
                # REQ-2219 (amended 2026-11-23): the Owner field names people; saving writes or
                # ends their data_product_owner rows. A product moved to another domain is
                # named again under it.
                # Amended 2026-11-23: the field names roles too, and only an org admin or a
                # current owner changes it.
                changed = await save_owner_field(
                    conn,
                    input.id,
                    input.domain_id,
                    input.owners,
                    roles=input.owner_roles,
                    stored_domain_id=None if stored is None else stored["domain_id"],
                    changer=_changer(info),
                    set_by=creator,
                )
        except (OwnerRefused, OwnerRoleRefused, OwnerChangeRefused) as refused:
            return _owner_refusal(refused, "data_product", input.id)
        if changed:
            await _reload_owner_rows(conn, changed)
    if creating:
        return MutationResult(
            success=True,
            message=f"Data product {input.id!r} created",
            code="schema.data_product_created",
            params={"data_product": input.id},
        )
    return MutationResult(
        success=True,
        message=f"Data product {input.id!r} updated",
        code="schema.data_product_updated",
        params={"data_product": input.id},
    )


async def _set_data_product_members(
    info: StrawberryInfo, product_id: str, table_ids: list[int], command_names: list[str]
) -> MutationResult:  # REQ-1634
    """A data product's members replaced, by the product's domain's writer: the one place
    membership changes. A member of another domain, one that does not exist, or a parameterized
    table is refused by name (data_product.members.<code>) and nothing changes."""
    from provisa.api.admin.capabilities import require_capability, require_right_in_domains
    from provisa.core.repositories import data_product as data_product_repo

    require_capability(info, "data_product_rw")
    pool = await _get_pool()
    async with pool.acquire() as conn:
        conn = cast("Connection", conn)
        stored = await data_product_repo.get(conn, product_id)
        if stored is None:
            return MutationResult(
                success=False,
                message=f"Data product {product_id!r} not found",
                code="schema.data_product_not_found",
                params={"data_product": product_id},
            )
        require_right_in_domains(info, "data_product_rw", {stored["domain_id"]})
        try:
            await data_product_repo.set_members(
                conn, product_id, table_ids=table_ids, commands=command_names
            )
        except data_product_repo.MembershipRefused as refused:
            return MutationResult(
                success=False,
                message=str(refused),
                code=f"data_product.members.{refused.code}",
                params={"data_product": product_id, **refused.params},
            )
    await _rebuild_schemas()  # membership is read by the runtime build (exports, meta, lineage)
    from provisa.dq.scan import reschedule_org_checkers

    await reschedule_org_checkers()  # REQ-2158: a member's type check follows its membership
    return MutationResult(
        success=True,
        message=f"Data product {product_id!r} members set",
        code="data_product.members.set",
        params={
            "data_product": product_id,
            "tables": len(set(table_ids)),
            "commands": len(set(command_names)),
        },
    )


async def _save_role(
    info: StrawberryInfo, input: RoleInput, *, creating: bool
) -> MutationResult:  # REQ-042, REQ-059, REQ-060, REQ-215, REQ-1531
    """A role saved: a create makes a new one, an update changes one that exists."""
    # REQ-1531: a role carries both capabilities and domain_access (REQ-1530), so minting one is
    # how a member would widen their own scope. It is the org_admin's act, gated by the right
    # that administers members.
    from provisa.api.admin.capabilities import require_capability
    from provisa.core.models import Role as RoleModel

    require_capability(info, "user_management")
    from provisa.core.db import STANDARD_ROLES
    from provisa.core.models import RoleRateLimit
    from provisa.core.repositories import role as role_repo

    if input.id in STANDARD_ROLES:  # REQ-2155
        return MutationResult(
            success=False,
            message=f"Role {input.id!r} is a standard role. Extend it with a role of your own "
            "that inherits from it.",
            code="schema.role_standard_locked",
            params={"role": input.id},
        )

    # REQ-1682: each constant session value is refused by name for what is wrong with it.
    from provisa.auth.attributes import normalize_name, session_constant_problem

    session_vars: dict[str, str] = {}
    for pair in input.session_vars:
        problem = session_constant_problem(pair.name)
        normalized = normalize_name(pair.name)
        named = pair.name
        if problem is None and normalized in session_vars:
            problem = ("name_repeated", f"Session value '{normalized}' is named twice")
            named = normalized
        if problem is not None:
            return MutationResult(
                success=False,
                message=problem[1],
                code=f"schema.role_session_var_{problem[0]}",
                params={"role": input.id, "name": named},
            )
        session_vars[normalized] = pair.value

    pool = await _get_pool()
    # REQ-1174: carry the per-role rate + query-complexity limits through to the model/DB.
    rl = input.rate_limit
    rate_limit = (
        RoleRateLimit(
            requests_per_second=rl.requests_per_second,
            max_query_complexity=rl.max_query_complexity,
            max_query_time_ms=rl.max_query_time_ms,
            # REQ-1174: the role's LLM budget, validated as the model is (amount > 0, a unit).
            llm_call_cap=_llm_limit(rl.llm_call_cap),
            llm_windows={
                w: limit
                for w in ("hour", "day", "week", "month")
                if (limit := _llm_limit(getattr(rl.llm_windows, w, None))) is not None
            },
        )
        if rl is not None
        else None
    )
    # REQ-2155: each parent must exist, be another role, be named once and not close a cycle.
    from provisa.security.inheritance import parent_map, parents_problem

    parents = list(input.parents)
    async with pool.acquire() as conn:
        existing = await role_repo.list_all(cast("Connection", conn))
    problem = parents_problem(input.id, parents, parent_map(existing))
    if problem is not None:
        return MutationResult(
            success=False,
            message=problem,
            code="schema.role_parent_invalid",
            params={"role": input.id, "parents": parents, "reason": problem},
        )
    # REQ-042/REQ-1337: the same two refusals the REST surface makes — an unknown capability,
    # and a platform right (the role's own or an ancestor's) defined by a caller who is not a
    # platform administrator.
    from provisa.api.admin._platform_guard import role_definition_problem, role_narrowing_problem
    from provisa.core.repositories import domain as domain_repo
    from provisa.security import domain_tree
    from provisa.security.inheritance import effective_capabilities

    inherited = sorted({c for p in parents for c in effective_capabilities(p, existing)})
    definition_problem = role_definition_problem(
        info.context["request"],
        input.capabilities,
        inherited,
        role_id=input.id,
        domain_access=input.domain_access,
    )
    if definition_problem is None:  # REQ-2155: a right no parent holds, refused by name
        async with pool.acquire() as conn:
            domains = await domain_repo.list_all(cast("Connection", conn))
        definition_problem = role_narrowing_problem(
            input.id,
            parents,
            input.capabilities,
            input.domain_access,
            input.residency_values,
            existing,
            domain_tree.parent_map(domains),
        )
    if definition_problem is not None:
        return MutationResult(
            success=False,
            message=str(definition_problem.detail),
            code=definition_problem.code,
            params={"role": input.id, **definition_problem.params},
        )
    # REQ-1531: a role hands out reach; whoever defines it must hold every domain the
    # definition adds to what the role reaches (its own list: reach is not inherited, REQ-2155).
    from provisa.api.admin.capabilities import require_reach_of_added_domains

    held = next((r for r in existing if r["id"] == input.id), None)
    # A create makes a new role and an update changes one: an id held by another role, or one no
    # role holds, is refused by name. A refused definition was refused above, for what it is.
    if creating and held is not None:
        return MutationResult(
            success=False,
            message=f"Role {input.id!r} already exists",
            code="schema.role_id_taken",
            params={"role": input.id},
        )
    if not creating and held is None:
        return MutationResult(
            success=False,
            message=f"Role {input.id!r} not found",
            code="schema.role_not_found",
            params={"role": input.id},
        )
    if not input.description.strip():  # REQ-2080
        return MutationResult(
            success=False,
            message=f"Role {input.id!r} needs a description of what it is for",
            code="schema.role_description_missing",
            params={"role": input.id},
        )
    if held is not None:
        # REQ-1531: redefining a role is an act in every domain it reaches now, not only in
        # the ones the change adds.
        require_right_in_domains(info, "user_management", held["domain_access"])
    require_reach_of_added_domains(
        info, None if held is None else held["domain_access"], input.domain_access
    )
    model = RoleModel(
        id=input.id,
        description=input.description,  # REQ-2080
        capabilities=input.capabilities,
        domain_access=input.domain_access,
        rate_limit=rate_limit,
        parents=parents,
        residency_values=input.residency_values,  # REQ-1921
        session_vars=session_vars,  # REQ-1682
        inactivity_days=input.inactivity_days,  # REQ-2077
        default_entitlements=input.default_entitlements,  # REQ-2219
        # REQ-1919: what the form does not carry is kept as the store holds it.
        **({} if held is None else {name: held[name] for name in role_repo.KEPT_ON_FORM_EDIT}),
    )
    async with pool.acquire() as conn:
        await role_repo.upsert(
            cast("Connection", conn),
            model,
            org_id=_resolve_admin_context(info),
        )
    # A new role has no state.schemas[role_id]/state.contexts[role_id] until some rebuild
    # runs; without this, the role is unusable until an unrelated mutation happens to trigger
    # one, and any prepared-plan cache keyed on schema_version would never see this role exist.
    await _rebuild_schemas()
    if creating:
        return MutationResult(
            success=True,
            message=f"Role {input.id!r} created",
            code="schema.role_created",
            params={"role": input.id},
        )
    return MutationResult(
        success=True,
        message=f"Role {input.id!r} updated",
        code="schema.role_updated",
        params={"role": input.id},
    )


async def _save_tag(
    info: StrawberryInfo,
    input: TagInput,
    *,
    creating: bool,
    cited: "list[LibraryCitationInput] | None" = None,
) -> MutationResult:  # REQ-1373, REQ-1375, REQ-1944, REQ-2208
    """A tag saved: a create makes a new one, an update changes one that exists. ``cited``, when
    given, is the whole set of the tag's definition citations (the sections that say why it
    exists), written with the tag in one transaction: one the library refuses leaves the tag
    and every citation unwritten. None leaves the citations as they are."""
    _require_tag_editor(info)
    from provisa.core.models import (
        DERIVED_TAG_IDS,
        SYSTEM_TAG_IDS,
        TAG_COPY_RULES,
        TAG_FIELD_POLICIES,
        TAG_OBJECT_TYPES,
        TAG_PARAM_POLICIES,
        TAG_PARAM_SEPARATOR,
        Tag as TagModel,
    )
    from provisa.core.repositories import tag as tag_repo
    from provisa.reference_library import citations, library

    # REQ-1467: a registry id is a base id. Accepting "entity:customer" here would define a
    # tag whose id parses as the system `entity` tag carrying a parameter, and every base-id
    # comparison downstream would then resolve the user tag to the intrinsic.
    if TAG_PARAM_SEPARATOR in input.id:
        return MutationResult(
            success=False,
            message=(
                f"Tag id {input.id!r} may not contain {TAG_PARAM_SEPARATOR!r} — "
                "the separator introduces a parameter value on an assignment"
            ),
            code="schema.tag_id_has_separator",
            params={"tag": input.id},
        )
    # REQ-2238: the grounded term is landed as the PROVISA_GOVERNANCE.TERM tag, so a steward tag of
    # that name (any case) would be overwritten by the term value unannounced.
    from provisa.core.modeling_tags import is_reserved_tag_name

    if is_reserved_tag_name(input.id):
        return MutationResult(
            success=False,
            message=f"Tag id {input.id!r} is reserved for the grounded term",
            code="schema.tag_id_reserved",
            params={"tag": input.id},
        )
    # REQ-1415: the id is listed in the catalog description suffix, so it is a slug: it can
    # never hold a comma or bracket, and no surface needs an escaping rule.
    from provisa.core.modeling_tags import TAG_SLUG_CHARSET, is_tag_slug

    if not is_tag_slug(input.id):
        return MutationResult(
            success=False,
            message=f"Tag id {input.id!r} may only contain {TAG_SLUG_CHARSET}",
            code="schema.tag_id_not_slug",
            params={"tag": input.id},
        )
    # REQ-1443: a derived tag is code-defined like a system tag, so it is reserved the same way.
    if input.id in SYSTEM_TAG_IDS + DERIVED_TAG_IDS:
        return MutationResult(
            success=False,
            message=f"Tag {input.id!r} is a system tag and cannot be redefined",
            code="schema.tag_system_immutable",
            params={"tag": input.id},
        )
    bad_scopes = [s for s in input.applies_to if s not in TAG_OBJECT_TYPES]
    if bad_scopes or not input.applies_to:
        return MutationResult(
            success=False,
            message=f"applies_to must be a non-empty subset of {list(TAG_OBJECT_TYPES)}",
            code="schema.tag_bad_scope",
            params={"tag": input.id, "scopes": ",".join(bad_scopes)},
        )
    for policy in (input.reason_policy, input.expires_policy):
        if policy not in TAG_FIELD_POLICIES:
            return MutationResult(
                success=False,
                message=f"Field policy must be one of {list(TAG_FIELD_POLICIES)}",
                code="schema.tag_bad_policy",
                params={"tag": input.id, "policy": policy},
            )
    if input.param_policy not in TAG_PARAM_POLICIES:  # REQ-1467
        return MutationResult(
            success=False,
            message=f"Parameter policy must be one of {list(TAG_PARAM_POLICIES)}",
            code="schema.tag_bad_param_policy",
            params={"tag": input.id, "policy": input.param_policy},
        )
    if (
        input.copy_to_derived is not None and input.copy_to_derived not in TAG_COPY_RULES
    ):  # REQ-1375
        return MutationResult(
            success=False,
            message=f"Copy to derived columns must be one of {list(TAG_COPY_RULES)}",
            code="schema.tag_bad_copy_rule",
            params={"tag": input.id, "rule": input.copy_to_derived},
        )
    model = TagModel(
        id=input.id,
        description=input.description,
        applies_to=list(input.applies_to),
        reason_policy=input.reason_policy,
        expires_policy=input.expires_policy,
        param_policy=input.param_policy,
        requires_citation=input.requires_citation,  # REQ-2208
        required=input.required,  # REQ-2208 (THE TAGS REPORT)
    )
    pool = await _get_pool()
    async with pool.acquire() as conn:
        existing = await tag_repo.get(cast("Connection", conn), input.id)
        # REQ-2208 (A TAG IS OFFERED BY DOMAIN): left out, the saved list stands.
        held_domains = None if existing is None else list(existing["allowed_domains"] or [])
        model.allowed_domains = (
            list(held_domains or [])
            if input.allowed_domains is None
            else [d.strip() for d in input.allowed_domains if d.strip()]
        )
        # A create makes a new tag and an update changes one: an id another tag holds, or one
        # no tag holds, is refused by name, and nothing is written.
        if creating and existing is not None:
            return MutationResult(
                success=False,
                message=f"Tag {input.id!r} already exists",
                code="schema.tag_id_taken",
                params={"tag": input.id},
            )
        if not creating and existing is None:
            return MutationResult(
                success=False,
                message=f"Tag {input.id!r} not found",
                code="schema.tag_not_found",
                params={"tag": input.id},
            )
        was_sensitive = bool(existing is not None and existing["sensitive"])
        model.sensitive = was_sensitive if input.sensitive is None else input.sensitive
        held_copy = "never" if existing is None else existing["copy_to_derived"]
        model.copy_to_derived = (
            held_copy if input.copy_to_derived is None else input.copy_to_derived
        )
        if model.sensitive != was_sensitive or (
            # REQ-1375: which derived columns a sensitive tag reaches, as its option does.
            model.sensitive and model.copy_to_derived != held_copy
        ):
            # REQ-1943: setting or clearing the Sensitive data option reveals or hides every
            # column carrying the tag -- in every domain, so the right must reach them all
            # (REQ-1944).
            require_right_in_domains(info, SENSITIVE_DATA, {ALL_DOMAINS})
        else:
            _require_tag_definer(info, was_sensitive)
        _require_tag_domains_right(info, held_domains, model.allowed_domains)
        c = cast("Connection", conn)
        for citation in cited or []:  # REQ-2208: a document the caller reads
            unread = await _unread_document(info, c, citation.document_id)
            if unread is not None:
                return unread
        try:
            async with c.transaction():
                await tag_repo.upsert(c, model)
                if cited is not None:
                    places = [
                        citations.Place(x.document_id, x.section_heading, x.section_page)
                        for x in cited
                    ]
                    await tag_repo.replace_definition_citations(
                        c, input.id, places, _caller_id(info)
                    )
        except library.LibraryRefused as exc:
            return MutationResult(
                success=False, message=str(exc), code=exc.code, params={"tag": input.id}
            )
        except RetiredNameTaken as exc:  # REQ-2248
            return retired_name_result(exc)
        outside = [] if creating else await _assignments_outside(info, c, model)
    await _refresh_config_tags()
    message = f"Tag {input.id!r} saved"
    if outside:
        keys = ", ".join(o["objectKey"] for o in outside)
        message += f"; these assignments are outside its allowed domains and stay: {keys}"
    return MutationResult(
        success=True,
        message=message,
        code="schema.tag_saved",
        params={"tag": input.id, **({} if creating else {"outside": outside})},
    )


def _require_tag_domains_right(
    info: StrawberryInfo, held: list[str] | None, domains: list[str]
) -> None:  # REQ-2208 (A TAG IS OFFERED BY DOMAIN)
    """Changing a tag's allowed domains needs what changing a source's needs
    (update_source_allowed_domains): source_registration, and reach of each domain the change opens
    the tag to -- every one, when it empties the list. A new tag that names none, or a save that
    leaves the list as it is, changes nothing."""
    from provisa.api.admin.capabilities import require_reach_of_added_domains

    if set(domains) == set(held or []):
        return
    require_capability(info, "source_registration")
    require_reach_of_added_domains(info, held, domains, empty_is_all=True)


async def _assignments_outside(
    info: StrawberryInfo, conn: "Connection", tag: Any
) -> list[dict]:  # REQ-2208 (A TAG IS OFFERED BY DOMAIN)
    """The tag's assignments on objects outside its allowed domains, which stay: those the caller
    may be told of (REQ-2152), each with its object's domains."""
    from provisa.api.admin.domain_guard import tag_assignments_outside
    from provisa.api.admin.read_rights import reader_for, tag_assignment_readable

    outside = await tag_assignments_outside(conn, tag.id, tag.allowed_domains)
    if not outside:
        return []
    reader = reader_for(info)
    return [
        {
            "tagId": row["tag_id"],
            "objectType": row["object_type"],
            "objectKey": row["object_key"],
            "domains": sorted(domains),
        }
        for row, domains in outside
        if await tag_assignment_readable(conn, reader, row)
    ]


async def _tag_domain_refusal(
    info: StrawberryInfo, conn: "Connection", tag_row: dict, model: Any
) -> "MutationResult | None":  # REQ-2208 (A TAG IS OFFERED BY DOMAIN)
    """An assignment on an object outside the tag's allowed domains, refused by name. An object
    in no domain (a role) is placed by its assigner: refused unless the caller acts in one of the
    tag's domains."""
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.admin.domain_guard import tag_offered, tag_target_domains

    allowed = sorted(tag_row.get("allowed_domains") or [])
    domains = await tag_target_domains(conn, model)
    if tag_offered(allowed, domains, allowed_domains_request(info.context["request"])):
        return None
    key = model.object_key()
    offered_in = ", ".join(allowed)
    if domains:
        said = f"{key} is in {', '.join(sorted(domains))}"
    else:
        said = f"{key} is in no domain, and you act in none of the tag's"
    return MutationResult(
        success=False,
        message=f"Tag {tag_row['id']!r} is offered only on objects of {offered_in}: {said}",
        code="schema.tag_domain_not_allowed",
        params={
            "tag": tag_row["id"],
            "objectKey": key,
            "allowedDomains": allowed,
            "domains": sorted(domains),
        },
    )


async def _save_metric(
    info: StrawberryInfo, input: MetricInput, *, creating: bool
) -> MutationResult:  # REQ-1317
    """A governed metric definition saved (REQ-1317): a create makes a new one, an update
    replaces one that exists. The expression must parse under sqlglot and contain at least one
    aggregate function -- hard error otherwise."""
    from provisa.api.admin.capabilities import require_capability
    from provisa.core.models import Metric as MetricModel
    from provisa.core.repositories import metric as metric_repo

    # REQ-1327 (amended 2026-11-14, item 2): authoring a metric asks create_view.
    require_capability(info, "create_view")
    from provisa.api.admin.capabilities import acting_role_of
    from provisa.security.default_grant import default_read_grant

    # REQ-1317: a metric created naming no role is read by the acting role and the org's default
    # read roles (REQ-2365); an update naming none keeps the roles it has (filled in below, from
    # the stored definition).
    named = None if input.visible_to is None else list(input.visible_to)
    try:
        model = MetricModel(
            name=input.name,
            expression=input.expression,
            datatype=input.datatype,
            description=input.description,
            ai_context=input.ai_context,
            term=input.term,  # REQ-2243
            visible_to=named
            if named is not None
            else (default_read_grant(acting_role_of(info)) if creating else []),
            # REQ-2319: nothing is public by default; an update not naming it keeps it.
            public=bool(input.public),
        )
    except ValueError as e:  # pydantic name validation (snake_case)
        return MutationResult(success=False, message=str(e))
    from provisa.api.admin.domain_guard import (
        expression_domains,
        metric_domains,
        require_domains,
    )
    from provisa.entitlements.owners import (
        MetricEditRefused,
        OwnerChangeRefused,
        OwnerRefused,
        require_may_edit_metric,
        save_metric_owners,
    )

    changer = _changer(info)
    owners_changed: set[str] = set()
    pool = await _get_pool()
    try:
        async with pool.acquire() as conn:
            # REQ-1531: a metric is an object of every domain its expression reads. Saving one
            # needs the domains the NEW expression reads, and those of the definition it
            # replaces -- replacing it is an act on that one too.
            reads = await expression_domains(cast("Connection", conn), input.name, input.expression)
            replaced = await metric_domains(cast("Connection", conn), input.name)
            # A create makes a new metric and an update changes one: a name another metric
            # holds, or one no metric holds, is refused by name, and nothing is written.
            if creating and replaced is not None:
                return MutationResult(
                    success=False,
                    message=f"Metric {input.name!r} already exists",
                    code="schema.metric_name_taken",
                    params={"metric": input.name},
                )
            if not creating and replaced is None:
                return MutationResult(
                    success=False,
                    message=f"Metric {input.name!r} not found",
                    code="schema.metric_not_found",
                    params={"metric": input.name},
                )
            # REQ-2342: an org admin edits any metric; anyone else needs the edit right in every
            # domain it reads and, to change one that exists, to be one of its owners: ownership
            # adds to the domain right, never bypasses it.
            if not (changer.org_admin and not creating):
                require_domains(info, reads | (replaced or set()))
            if not creating:
                await require_may_edit_metric(cast("Connection", conn), input.name, changer)
                stored = await metric_repo.get(cast("Connection", conn), input.name)
                assert stored is not None  # replaced is not None: the metric exists
                # REQ-1320: from_fact is server-owned -- only a fact's registration sets it, and
                # MetricInput carries no such field -- so an update explicitly keeps the stored
                # marker; a create is hand-authored, from_fact None.
                kept: dict = {"from_fact": stored["from_fact"]}
                if named is None:
                    kept["visible_to"] = list(stored["visible_to"])
                if input.public is None:  # REQ-2319
                    kept["public"] = stored["public"]
                model = model.model_copy(update=kept)
            async with cast("Connection", conn).transaction():
                compiled = await MetricCheck.begin(cast("Connection", conn))  # REQ-2438
                await metric_repo.upsert(cast("Connection", conn), model)
                # REQ-2342: the Owner field names people; saving writes or ends their
                # metric_owner rows naming it. Only an org admin or a current owner changes it.
                owners_changed = await save_metric_owners(
                    cast("Connection", conn),
                    input.name,
                    input.owners,
                    changer=changer,
                    set_by=changer.user_id,
                )
                # REQ-2438: compiled as the next build compiles it, before it is stored.
                await compiled.require(cast("Connection", conn), saved={input.name})
                # REQ-1318: every registered view whose view_metrics spec references this
                # metric regenerates its stored view_sql against the UPDATED definition.
                # Free-hand view_sql born from inline metric() calls carries no stored
                # provenance and is not regenerated (config-path views regenerate on reload).
                from provisa.api.admin._metric_views import regenerate_metric_views

                regenerated = await regenerate_metric_views(
                    cast("Connection", conn), input.name, identity=_writer_identity(info)
                )
            if owners_changed:
                await _reload_owner_rows(cast("Connection", conn), owners_changed)
    except MetricNotCompiled as refused:  # REQ-2438
        async with pool.acquire() as conn:
            return await metric_refusal(info, cast("Connection", conn), refused, saved={input.name})
    except MetricEditRefused as refused:  # REQ-2342
        return _metric_edit_refusal(refused)
    except (OwnerRefused, OwnerChangeRefused) as refused:  # REQ-2342
        return _owner_refusal(refused, "metric", input.name)
    except RetiredNameTaken as taken:  # REQ-2248
        return retired_name_result(taken)
    except RewriteRefused as refused:  # REQ-2516
        return MutationResult(
            success=False,
            message=str(refused),
            code="schema.metric_rewrites_materialized",
            params={"metric": input.name, "views": refused.views},
        )
    except ValueError as e:  # REQ-1317/1318: invalid expression / spec no longer compiles
        return MutationResult(success=False, message=str(e))
    # Always rebuild: state.metrics (raw-SQL `metrics.<name>` expansion) and the
    # per-role schema metric blocks republish from the DB registry on rebuild.
    await _rebuild_schemas()
    if regenerated:
        return MutationResult(
            success=True,
            message=(
                f"Metric {input.name!r} saved; regenerated view(s): "
                + ", ".join(sorted(regenerated))
            ),
            code="schema.metric_saved_regenerated",
            params={"metric": input.name, "views": ", ".join(sorted(regenerated))},
        )
    return MutationResult(
        success=True,
        message=f"Metric {input.name!r} saved",
        code="schema.metric_saved",
        params={"metric": input.name},
    )


def _cardinality_problem(input: RelationshipInput) -> "MutationResult | None":
    from provisa.core.models import Cardinality

    try:
        Cardinality(input.cardinality)
    except ValueError:
        return MutationResult(
            success=False,
            message=f"Invalid cardinality: {input.cardinality!r}",
            code="schema.invalid_cardinality",
            params={"cardinality": input.cardinality},
        )
    return None


def _relation_kind_problem(input: RelationshipInput) -> "MutationResult | None":  # REQ-2371
    from provisa.core.models import RelationKind

    if input.relation_kind is None:
        return None
    try:
        kind = RelationKind(input.relation_kind)
    except ValueError:
        return MutationResult(
            success=False,
            message=f"Invalid relationship kind: {input.relation_kind!r}",
            code="schema.invalid_relation_kind",
            params={"kind": input.relation_kind},
        )
    # REQ-2371 (amended 2026-12-03): a one-to-one has no one side to be the parent. The
    # cardinality was checked first (_cardinality_problem).
    from provisa.core.models import HierarchyRefused, hierarchy_refused

    if hierarchy_refused(kind, input.cardinality):
        return MutationResult(
            success=False,
            message=str(HierarchyRefused(input.id)),
            code="schema.hierarchical_one_to_one",
            params={"relationship": input.id},
        )
    return None


@dataclass
class _HeldBuild:  # REQ-1914
    """The relationship saves of one batch: how many were stored, the batch's end building once
    when any was."""

    saved: int = 0


# REQ-1914: a batch of writes builds once. Outside a batch (None) each save builds itself.
_held_build: ContextVar[_HeldBuild | None] = ContextVar("relationship_build_held", default=None)


@asynccontextmanager
async def relationships_built_once() -> AsyncIterator[None]:  # REQ-1914
    """The relationships saved inside this block are built together, once, when it ends: each
    save stores and checks its relationship as alone, and leaves the schema build to the block. A
    block inside another leaves it to the outer one. The build runs however the block ends, since
    what was stored before an error is committed."""
    if _held_build.get() is not None:
        yield
        return
    held = _HeldBuild()
    token = _held_build.set(held)
    try:
        yield
    finally:
        _held_build.reset(token)
        if held.saved:
            await _rebuild_schemas()


@passes_on
def _build_saved_relationship() -> Coroutine[Any, Any, bool]:
    """The build after one relationship is stored: now, or at the end of the batch it is part of
    (REQ-1914). A plain function, so the build's recorded cause is the save calling it."""
    held = _held_build.get()
    if held is None:
        return _rebuild_schemas()
    held.saved += 1
    return _left_to_batch()


async def _left_to_batch() -> bool:
    """A held save's build: the batch's end runs it. Answers as a build that was not a reload."""
    return False


async def save_relationship(
    input: RelationshipInput,
    *,
    set_by: str | None,
    changer: Any,
    needs_review: bool,
    creating: bool,
    proposed_kind: "RelationKind | None" = None,
) -> MutationResult:  # REQ-019, REQ-020, REQ-1948, REQ-2371
    """Store a relationship whose author has already been authorized: by holding the right in
    the source table's domain (the mutation above), or by the approvals of the domains the
    relationship touches (REQ-1948). ``needs_review`` flags an edge the target's domain has not
    seen (REQ-1531). ``creating``: a new relationship, whose id must be free; else one that
    exists, changed. ``set_by``: who the owner rows its Owner field writes are recorded as set
    by (REQ-2219); ``changer`` who changes it (``entitlements.owners.Changer``): only an org admin
    or a current owner changes it (REQ-2219, amended 2026-11-23). ``proposed_kind``
    (REQ-2371): a kind proposed for a relationship the caller makes, given to it unconfirmed
    when it is new in place of the suggested kind. A change that leaves a metric that joins over
    it not compiling raises ``MetricNotCompiled`` (REQ-2438) and stores nothing."""
    from provisa.core.models import Relationship as RelModel, Cardinality, RelationKind
    from provisa.core.repositories import relationship as rel_repo
    from provisa.entitlements.owners import (
        OwnerChangeRefused,
        OwnerRefused,
        OwnerRoleRefused,
        save_relationship_owners,
    )
    from provisa.core.term_tags import (
        TagLossRefused,
        TermTagRefused,
        inherited_snapshot,
        tag_changes_of_moves,
    )

    _invalid = _cardinality_problem(input) or _relation_kind_problem(input)
    if _invalid is not None:
        return _invalid
    pool = await _get_pool()
    # REQ-1586: a junction end is an ordered column list paired positionally against the
    # relationship's own key, so the two lists must be the same length. Saving a mismatch would
    # produce an edge the compiler can only reject at query time.
    if input.via_table:
        _via_src = key_list(input.via_source_column)
        _via_tgt = key_list(input.via_target_column)
        if len(_via_src) != len(key_list(input.source_column)) or len(_via_tgt) != len(
            key_list(input.target_column or "")
        ):
            return MutationResult(
                success=False,
                message=(
                    "Junction key lists must pair positionally with the relationship's own "
                    "source and target keys"
                ),
                code="schema.relationship_junction_key_mismatch",
                params={"relationship": input.id},
            )

    model = RelModel(
        id=input.id,
        source_table_id=input.source_table_id,
        target_table_id=input.target_table_id or "",
        source_column=input.source_column,
        target_column=input.target_column or "",
        cardinality=Cardinality(input.cardinality),
        materialize=input.materialize,
        refresh_interval=input.refresh_interval,
        target_function_name=input.target_function_name or None,
        function_arg=input.function_arg or None,
        alias=input.alias or None,
        graphql_alias=getattr(input, "graphql_alias", None) or None,
        disable_cypher=getattr(input, "disable_cypher", False),
        same_entity=input.same_entity,  # REQ-2141
        # REQ-2371: a kind the steward states confirms it; none stated keeps the stored one.
        relation_kind=None if input.relation_kind is None else RelationKind(input.relation_kind),
        relation_kind_confirmed=input.relation_kind is not None,
        # REQ-1586: the junction declaration travels with the edge on save.
        via_table=input.via_table,
        via_source_column=input.via_source_column,
        via_target_column=input.via_target_column,
        via_type_column=input.via_type_column or None,
        via_type_value=input.via_type_value or None,
        via_label_source=input.via_label_source,
        # REQ-2099: the parameters the edge feeds travel with it on save.
        parameters={p.parameter: p.source_column for p in input.parameters},
    )
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        from provisa.api.admin._fake_guard import relationship_fake_refusal

        _refusal, _ends = await _relationship_tables(_conn, input)
        if _refusal is None:
            _refusal = await _relationship_id_refusal(_conn, input, creating=creating)
        if _refusal is None:
            _refusal = await _relationship_alias_refusal(_conn, input, _ends["source"]["id"])
        if _refusal is None and input.same_entity:
            _refusal = await _same_entity_refusal(
                _conn, input, _ends["source"], _ends.get("target")
            )
        if _refusal is not None:
            return _refusal
        # REQ-2281 (amended 2026-12-01): entity edges follow from the relationship kind, so a
        # changed kind re-derives them once the save is built; REQ-2371 (amended 2026-12-02): an
        # association's edges carry its own name, so a changed alias re-derives them too.
        kind_before = await _relationship_kind(_conn, input.id)
        try:
            async with _conn.transaction():
                compiled = await MetricCheck.begin(_conn)  # REQ-2438
                tags_before = await inherited_snapshot(_conn)  # REQ-2145
                ends = {"source": "Source", "target": "Target", "junction": "Junction"}
                read = {ends[end]: row["id"] for end, row in _ends.items()}
                await rel_repo.require_registered_columns(_conn, model, resolved=read)  # REQ-2400
                await rel_repo.upsert(_conn, model, proposed_kind=proposed_kind, resolved=read)
                # REQ-1494: the edge's two columns, both faked, must declare one fake; the save
                # is undone when they do not.
                await relationship_fake_refusal(_conn, input.id)
                # REQ-2145: key refs it re-homed off a tagged term; undone when unconfirmed.
                await tag_changes_of_moves(
                    _conn,
                    tags_before,
                    confirm_tag_loss=input.confirm_tag_loss,
                    carry_tags=input.carry_tags,
                )
                # REQ-2219 (amended 2026-11-23): the Owner field names people and roles; saving
                # writes or ends their relationship_owner rows naming it (its names were just
                # stored). Only an org admin or a current owner changes it.
                owners_changed = await save_relationship_owners(
                    _conn,
                    input.id,
                    input.owners,
                    roles=input.owner_roles,
                    changer=changer,
                    set_by=set_by,
                )
                await compiled.require(_conn)
        except (OwnerRefused, OwnerRoleRefused, OwnerChangeRefused) as refused:
            return _owner_refusal(refused, "relationship", input.id)
        except _FakeRefusedSave as refused:
            return refused.result
        except RetiredNameTaken as taken:  # REQ-2248
            return retired_name_result(taken)
        except rel_repo.RelationshipWithoutColumns as unjoined:
            return MutationResult(
                success=False,
                message=str(unjoined),
                code=f"schema.relationship_{unjoined.end}_column_missing",
                params={"relationship": unjoined.rel_id},
            )
        except rel_repo.ColumnNotRegistered as absent:  # REQ-2400
            from provisa.api.admin.schema_mutation_ops import column_not_registered_result

            return column_not_registered_result(absent)
        except KeyColumnUnsized as unsized:  # REQ-826
            return _ops.key_column_unsized_result(unsized)
        except rel_repo.ReservedRelationshipPrefix as reserved:
            return MutationResult(
                success=False,
                message=str(reserved),
                code="schema.relationship_id_reserved",
                params={"id": reserved.rel_id, "prefix": reserved.prefix},
            )
        except (TagLossRefused, TermTagRefused) as refused:
            return _tag_move_refusal(refused)
        if owners_changed:
            await _reload_owner_rows(_conn, owners_changed)
        if needs_review:
            # REQ-1531: re-assert AFTER the upsert. rel_repo.upsert clears needs_review on conflict
            # (REQ-020 treats a save as an explicit re-review), and a cross-domain edge is not the
            # source steward's to clear — the flag is the other domain's notice that its tables are
            # now reachable through an edge it did not define.
            await rel_repo.flag_for_review(_conn, [input.id])
        if input.record_candidate and not input.target_function_name:
            _rres = await _conn.execute_core(
                select(relationships.c.source_table_id, relationships.c.target_table_id).where(
                    relationships.c.id == input.id
                )
            )
            rel_row = _rres.fetchone()
            if rel_row and rel_row.target_table_id is not None:
                # DO UPDATE sets the same literal values it inserts (accepted / 1.0 /
                # 'SQL modeling (admin)'), so an EXCLUDED-column upsert is equivalent.
                await _conn.upsert(
                    relationship_candidates,
                    {
                        "source_table_id": rel_row.source_table_id,
                        "target_table_id": rel_row.target_table_id,
                        "source_column": input.source_column,
                        "target_column": input.target_column or None,
                        "cardinality": input.cardinality,
                        "confidence": 1.0,
                        "reasoning": "SQL modeling (admin)",
                        "suggested_name": input.id,
                        "scope": "admin",
                        "status": "accepted",
                    },
                    index_elements=[
                        "source_table_id",
                        "source_column",
                        "target_table_id",
                        "target_column",
                    ],
                    update_columns=["status", "confidence", "reasoning"],
                )
        from provisa.core.models import EDGE_KINDS, RelationKind

        kind_after = await _relationship_kind(_conn, input.id)
        # REQ-2371 (amended 2026-12-03): hierarchical and related relationships are entity edges
        # under their own names, so a changed alias of one re-derives them too.
        rederive = (
            kind_after != kind_before
            or (
                kind_after is not None
                and kind_before is not None
                and RelationKind(kind_after[0]) in EDGE_KINDS
                and kind_after[1] != kind_before[1]
            )
        ) and await _entities_grounded(_conn)
    await _build_saved_relationship()
    if rederive:
        from provisa.api import _entity_tables

        await _entity_tables.relationship_kind_changed()
    return MutationResult(
        success=True,
        message=f"Relationship {input.id!r} saved",
        code="schema.relationship_saved",
        params={"relationship": input.id},
    )


async def _entities_grounded(conn: "Connection") -> bool:
    """Whether a term of the org is grounded to a column as an entity: without one no relationship
    yields an entity edge (REQ-2371)."""
    from provisa.entities.groundings import entity_sources

    return bool(await entity_sources(conn))


async def _relationship_kind(conn: "Connection", rel_id: str) -> tuple[str, str | None] | None:
    """The stored kind and alias of relationship ``rel_id``, None when it is not stored."""
    row = (
        await conn.execute_core(
            select(relationships.c.relation_kind, relationships.c.alias).where(
                relationships.c.id == rel_id
            )
        )
    ).fetchone()
    return None if row is None else (row.relation_kind, row.alias)


def _rule_refusal(code: str, message: str, params: "dict | None" = None) -> Any:
    from provisa.api.admin.relationship_approvals import Refusal

    return Refusal(code, message, dict(params or {}))


async def _relationship_decision_refusal(
    info: StrawberryInfo, req: dict, *, executing: bool
) -> "MutationResult | None":  # REQ-1948
    """Why the caller may not reject (or, ``executing``, carry out) a relationship request.
    A refused attempt is written to the org's administrative trail."""
    from provisa.api.admin import relationship_approvals as rule

    involved, reach, user_id = await _request_decision_scope(info, req)
    refusal = rule.rejection_refusal(
        user_id=user_id,
        requested_by=req["requested_by"],
        involved=involved,
        reach=reach,
        tables=rule.tables_named(req["payload"]),
    )
    if refusal is None and executing:
        refusal = rule.incomplete_refusal(involved, req["approvals"], req["requested_by"])
    if refusal is None:
        return None
    await _record_request_decision(info, req, "execute" if executing else "reject", refusal=refusal)
    return MutationResult(
        success=False, message=refusal.message, code=refusal.code, params=refusal.params
    )


async def _execution_refusal(info: StrawberryInfo, req: dict) -> "MutationResult | None":
    """Why the caller may not carry out ``req``, for every request type: executing is open to the
    users who may decide the request, and only once it has had its approvals."""
    from provisa.api.admin import relationship_approvals as rule
    from provisa.api.admin.capabilities import _identity_from_info, require_capability

    if req["request_type"] == rule.REQUEST_TYPE:
        return await _relationship_decision_refusal(info, req, executing=True)
    from provisa.api.admin.request_queue import deciding_right

    try:
        require_capability(info, deciding_right(req["request_type"]))
    except PermissionError as e:
        return MutationResult(success=False, message=str(e))
    identity = _identity_from_info(info)
    refusal = rule.repeat_refusal(
        user_id=getattr(identity, "user_id", None), requested_by=req["requested_by"], approvals=[]
    ) or rule.count_refusal(req["approvals"], req["requested_by"], req["required_approvals"])
    if refusal is None:
        return None
    await _record_request_decision(info, req, "execute", refusal=refusal)
    return MutationResult(
        success=False, message=refusal.message, code=refusal.code, params=refusal.params
    )


async def _request_decision_scope(
    info: StrawberryInfo, req: dict
) -> "tuple[frozenset[str], frozenset[str] | None, str | None]":
    """The domains the request touches, the caller's reach of the right, and the caller. Only a
    relationship request is decided by domains (REQ-1948); any other touches none here."""
    from provisa.api.admin import relationship_approvals as rule
    from provisa.api.admin.capabilities import _identity_from_info, right_reach
    from provisa.api.app import state

    identity = _identity_from_info(info)
    user_id = getattr(identity, "user_id", None)
    if req["request_type"] != rule.REQUEST_TYPE:
        return frozenset(), None, user_id
    pool = await _get_pool()
    async with pool.acquire() as conn:
        involved = await rule.domains_involved(cast("Connection", conn), req["payload"])
    return involved, right_reach(identity, state, rule.RIGHT), user_id


async def _record_request_decision(
    info: StrawberryInfo, req: dict, action: str, *, refusal: Any = None
) -> None:  # REQ-1948
    from provisa.api.admin import relationship_approvals as rule

    involved, reach, user_id = await _request_decision_scope(info, req)
    await rule.record(
        await _get_pool(),
        org_id=_resolve_admin_context(info),
        action=action,
        request=req,
        actor=user_id,
        involved=involved,
        reach=reach,
        refusal=refusal,
    )


class _NeedsMaterializeRight(Exception):  # REQ-2516
    """Raised in a save's transaction, so that nothing of it is stored: the caller does not hold the
    right to materialize a view in every one of ``domains``."""

    def __init__(self, domains: "frozenset[str]") -> None:
        super().__init__(", ".join(sorted(domains)))
        self.domains = domains


def _writer_identity(info: StrawberryInfo) -> Any:
    from provisa.api.admin.capabilities import _identity_from_info

    return _identity_from_info(info)


async def perform_request_creation(info: StrawberryInfo, req: dict) -> MutationResult:
    """Create what a creation request asks for, through the code the direct mutation uses.

    The one place a request of any type is carried out, for the REST queue and the GraphQL
    mutation alike. A relationship or a view is stored on its approvals' authority, not under the
    approver's own create right (REQ-1327(5), REQ-1948): a holder of approve_view who may not
    author a view still carries out the view it approved. A table or source is created as the
    caller, under the caller's own gates; a webhook is exposed by the schema rebuild once its
    request is marked executed (REQ-209). The caller marks the request executed when this
    succeeds.
    """

    kind = req["request_type"]
    from provisa.api.admin import access_requests, improvement_requests

    if access_requests.is_access_request(req):  # REQ-2340
        return await access_requests.carry_out(info, req)
    if improvement_requests.is_improvement(req):
        # REQ-2467: it changes nothing. Whoever accepts it made the change, with their own rights.
        return _request_executed(req["id"])
    if kind == "document_domains":  # REQ-2282: an org admin approved a document's new domains
        from provisa.api.admin.reference_library_router import carry_out_domains_request

        return await carry_out_domains_request(req["payload"])
    if kind == "entity_grounding":  # REQ-2281: the column's stewards approved the grounding
        from provisa.api.admin import entities_router

        return await entities_router.carry_out_request(info, req["payload"])
    if kind == "entity_exclusion":  # REQ-2281: an entity steward approved the exclusion
        from provisa.api.admin import entities_router

        return await entities_router.carry_out_exclusion_request(info, req["payload"])
    if kind == "relationship":
        try:
            return await save_relationship(
                _rebuild_relationship_input(req["payload"]),
                set_by=_writer_id(info),
                changer=_changer(info),
                needs_review=False,
                creating=True,  # a request is for a new relationship
            )
        except MetricNotCompiled as refused:  # REQ-2438
            async with (await _get_pool()).acquire() as conn:
                return await metric_refusal(info, cast("Connection", conn), refused)
    if is_materialize(req):  # REQ-2516: on the approval's authority, by a holder of the right
        return await materialize_view_request(info, req["payload"])
    if kind == "view":  # REQ-1327(5): on the approval's authority
        return await _ops.register_table(info, _rebuild_table_input(req["payload"]), approved=True)
    if kind == "property_graph":  # REQ-2515: on the approval's authority
        from provisa.api import property_graphs

        return await property_graphs.carry_out(info, req["payload"])
    if kind == "table":  # REQ-1792: "table" is the MCP-proposal kind
        table = _rebuild_table_input(req["payload"])
        # Same strawberry-decorator signature limitation as the other in-module mutation calls.
        return await Mutation().register_table(info, table)  # pyright: ignore[reportCallIssue]
    if kind == "source":  # REQ-1792
        source = _rebuild_source_input(req["payload"])
        return await Mutation().create_source(info, source)  # pyright: ignore[reportCallIssue]
    if kind == "webhook":
        # REQ-209: approving a webhook only requires marking this request executed (the caller
        # does) — the schema-build gate then exposes the webhook whose latest request is
        # executed. Verify the webhook still exists; the rebuild follows the mark.
        wh_name = req["payload"]["name"]
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _ex = await conn.execute_core(
                select(tracked_webhooks.c.id).where(tracked_webhooks.c.name == wh_name)
            )
            exists = _ex.scalar()
        if not exists:
            return MutationResult(
                success=False,
                message=f"Webhook {wh_name!r} not found",
                code="schema.webhook_not_found",
                params={"webhook": wh_name},
            )
        return MutationResult(
            success=True,
            message=f"Approved webhook {wh_name!r}",
            code="schema.webhook_approved",
            params={"webhook": wh_name},
        )
    return MutationResult(
        success=False,
        message=f"Unknown request type {kind!r}",
        code="schema.unknown_request_type",
        params={"type": kind},
    )


async def materialize_view_request(info: StrawberryInfo, payload: dict) -> MutationResult:
    """A view created materialized as requested, or a stored one changed as requested (REQ-2516)."""
    from provisa.api.admin import materialize_right as mr

    input = _rebuild_table_input(payload)
    made = payload.get(mr.FORM)
    if made is not None and made["kind"] == mr.FACT:
        return await _single()._register_fact(
            info, _rebuilt(FactInput, made["input"]), approved=True
        )
    if made is not None:
        from provisa.api.admin import code_resolver

        return await code_resolver.save(
            info,
            _rebuilt(CodeResolverInput, made["input"]),
            creating=made["creating"],
            approved=True,
        )
    if payload[mr.ASKED] != mr.CREATE:
        return await _single()._update_table(info, input, requested=payload)
    golden = payload.get(mr.GOLDEN)
    from provisa.core.models import GoldenRecord

    return await _ops.register_table(
        info, input, approved=True, golden_record=None if golden is None else GoldenRecord(**golden)
    )


def _request_executed(request_id: int) -> MutationResult:
    return MutationResult(
        success=True,
        message=f"Executed creation request #{request_id}",
        code="schema.request_executed",
        params={"id": request_id},
    )


def _request_rejected(request_id: int) -> MutationResult:
    return MutationResult(
        success=True,
        message=f"Rejected creation request #{request_id}",
        code="schema.request_rejected",
        params={"id": request_id},
    )


async def _decided_in_queue(
    call: "Callable[[], Awaitable[dict]]", done: "Callable[[dict], MutationResult]"
) -> MutationResult:
    """The REST queue's decision ``call``, asked over GraphQL: ``done`` of its answer, or its
    refusal as a result, so both surfaces keep one implementation and one set of codes."""
    from fastapi import HTTPException

    from provisa.api.errors import ApiError

    try:
        row = await call()
    except ApiError as refused:
        return MutationResult(
            success=False,
            message=str(refused.detail),
            code=refused.code,
            params=refused.params,
        )
    except HTTPException as refused:
        if refused.status_code in (404, 409):
            return MutationResult(
                success=False,
                message="Request not found or already resolved",
                code="schema.request_not_pending",
            )
        return MutationResult(success=False, message=str(refused.detail))
    return done(row)


async def request_carried_out(req: dict) -> None:
    """What follows marking a request executed: a webhook is exposed by the schema rebuild that
    reads its latest request's status (REQ-209), so the rebuild comes after the mark."""
    if req["request_type"] == "webhook":
        await _rebuild_schemas()


async def _require_tag_target_domains(
    info: StrawberryInfo, conn: "Connection", model
) -> "MutationResult | None":  # REQ-1531
    """Gate a tag assignment on its target's domains. A target that is not there is the caller's
    not-found, answered as one; a domain the caller does not reach raises."""
    from provisa.api.admin.domain_guard import (
        DomainLookupError,
        require_domains,
        tag_target_domains,
    )

    try:
        domains = await tag_target_domains(conn, model)
    except DomainLookupError as missing:
        return MutationResult(
            success=False,
            message=f"The object this tag assignment names does not exist: {missing}",
            code="schema.tag_target_not_found",
            params={"objectType": model.object_type},
        )
    require_domains(info, domains)
    return None


def _assignment_target_problem(model) -> "MutationResult | None":  # REQ-1377
    """Reject an assignment whose typed target fields don't match its object_type."""
    from provisa.core.models import TAG_OBJECT_TYPES

    required = {
        "source": model.source_id,
        "table": model.table_id,
        "column": model.table_id is not None and model.column_name,
        "relationship": model.relationship_id,
        "command": model.command_name,
        # REQ-1159: an output column of a command, named by the command and the column.
        "command_column": model.command_name is not None and model.column_name,
        "term": model.term_id,  # REQ-2145
        "product": model.product_id,  # REQ-1634
        "document": model.document_id,  # REQ-2208
        # REQ-2208: a section is named by its heading, or by its page when it has none.
        "section": model.document_id is not None
        and (bool(model.section_heading) or model.section_page is not None),
        "rls_rule": model.rls_rule_id,  # REQ-2208
        "role": model.role_id,
        "metric": model.metric_name,
        "agent": model.agent_name,  # REQ-2465
        "domain": model.domain_id,  # REQ-1375 (amended 2026-12-08)
    }
    if model.object_type not in TAG_OBJECT_TYPES:
        return MutationResult(
            success=False,
            message=f"object_type must be one of {list(TAG_OBJECT_TYPES)}",
            code="schema.tag_bad_object_type",
            params={"objectType": model.object_type},
        )
    if not required[model.object_type]:
        return MutationResult(
            success=False,
            message=f"Missing target identifier for a {model.object_type!r} tag assignment",
            code="schema.tag_bad_target",
            params={"objectType": model.object_type},
        )
    return None


def _require_tag_editor(info: StrawberryInfo, object_type: str | None = None) -> None:  # REQ-1944
    """The surface gate for tag definitions and assignments: a table editor, or a holder of
    sensitive_data (whose reach the per-tag checks then narrow); for an assignment on a data
    product, a term, a library document or section, a row rule or a role, the right that curates
    it. Admits the caller to ask; what the edit then needs is decided once the tag is known."""
    from provisa.api.admin.capabilities import has_capability

    if object_type in TAG_CURATING_RIGHTS:
        require_capability(info, TAG_CURATING_RIGHTS[object_type])
        return
    if not has_capability(info, SENSITIVE_DATA):
        require_capability(info, "table_registration")


def _require_tag_definer(info: StrawberryInfo, sensitive: bool) -> None:  # REQ-1944, REQ-2208
    """Editing a tag's definition, its option left as it is: a sensitive tag's is maintained by
    whoever governs sensitive columns across the org, or by a table editor as before
    (:func:`_require_sensitive_tag_definer`); any other tag's by a table editor."""
    if sensitive:
        _require_sensitive_tag_definer(info)
    else:
        require_capability(info, "table_registration")


def _require_sensitive_tag_definer(info: StrawberryInfo) -> None:  # REQ-1944
    """Editing a sensitive tag's definition (not its option): a table editor as before, or a
    holder of sensitive_data reaching every domain -- the tag hides columns in all of them."""
    from provisa.api.admin.capabilities import has_capability, holds_right_in_domains

    if holds_right_in_domains(info, SENSITIVE_DATA, {ALL_DOMAINS}):
        return
    if not has_capability(info, "table_registration"):
        require_right_in_domains(info, SENSITIVE_DATA, {ALL_DOMAINS})


async def _require_tag_assignment_right(  # REQ-1943, REQ-1944
    info: StrawberryInfo,
    conn: "Connection",
    tag_row: dict,
    object_type: str,
    table_id: int | None,
    term_id: int | None = None,
    product_id: str | None = None,
    rule_domains: set[str] | None = None,
    command: Any = None,
) -> None:
    """A sensitive tag on a column decides how its values are hidden: sensitive_data in the
    domain of the column's table (REQ-1944), and on a term in the domains of the columns it holds
    (REQ-2145). A tag on a data product is its editor's act in its domain (REQ-1634), and on a
    library document or section its curator's (REQ-2208). A tag on a row rule is masking_config's
    in the domains the rule decides rows in, one on a role user_management's (REQ-2208). Any other
    assignment is a table editor's act."""
    if object_type == "rls_rule":  # REQ-2208
        assert rule_domains is not None  # the caller resolved the rule's domains
        require_right_in_domains(info, "masking_config", rule_domains)
        return
    if object_type == "role":
        require_capability(info, "user_management")
        return
    if object_type == "domain":  # REQ-1375 (amended 2026-12-08): the domain's editor
        require_capability(info, "org_settings")
        return
    if object_type == "term":  # REQ-2145: what the term's columns are hidden by
        from provisa.core.repositories import glossary as glossary_repo

        from provisa.core.term_tags import FLOWING_TAGS

        assert term_id is not None  # _assignment_target_problem: a term assignment names it
        if tag_row["sensitive"] and tag_row["id"] in FLOWING_TAGS:
            domains = (await glossary_repo.term_domains(conn)).get(term_id, set())
            require_right_in_domains(info, SENSITIVE_DATA, domains)
        # Any other tag on a term stays on the term (REQ-2145, TERMS TAKE ANY TAG): curation of
        # the term, which _require_term_tagger asked.
        return
    if object_type == "product":  # REQ-1634: the product's editor, in the product's domain
        from provisa.core.repositories import data_product as data_product_repo

        assert product_id is not None  # _assignment_target_problem: a product assignment names it
        product = await data_product_repo.get(conn, product_id)
        assert product is not None  # tag_target_domains refused a product that is not there
        require_right_in_domains(info, "data_product_rw", {product["domain_id"]})
        return
    if object_type == "agent":  # REQ-2465: the agent's owner, in the agent's domain
        from provisa.api.admin.domain_guard import tag_target_domains

        assert command is not None  # the assignment itself, which names the agent
        require_right_in_domains(info, "agent_rw", await tag_target_domains(conn, command))
        return
    if object_type in ("document", "section"):
        # REQ-2208: the library's curator; tag_target_domains placed it in the document's domains.
        # A sensitive tag hides nothing on a document: no value of it is served by a column.
        require_capability(info, "glossary_rw")
        return
    if tag_row["sensitive"] and object_type == "command_column":  # REQ-1159
        # A sensitive tag on a command's output column hides its values as on a table column's:
        # sensitive_data in the command's domain.
        from provisa.api.admin.domain_guard import tag_target_domains

        assert command is not None  # _assignment_target_problem: it names its command
        require_right_in_domains(info, SENSITIVE_DATA, await tag_target_domains(conn, command))
        return
    if not (tag_row["sensitive"] and object_type == "column"):
        require_capability(info, "table_registration")
        return
    from provisa.api.admin.domain_guard import table_domain

    assert table_id is not None  # _assignment_target_problem: a column names its table
    require_right_in_domains(info, SENSITIVE_DATA, {await table_domain(conn, table_id)})


# ---------------------------------------------------------------------------
# Citations of the reference library by tags and their assignments (REQ-2208)
# ---------------------------------------------------------------------------


def _assignment_model(input: TagAssignmentInput) -> Any:
    """The assignment a ``TagAssignmentInput`` names (its object; the why is not read)."""
    from provisa.core.models import TagAssignment as TagAssignmentModel

    return TagAssignmentModel(
        tag_id=input.tag_id,
        object_type=input.object_type,
        source_id=input.source_id,
        table_id=input.table_id,
        column_name=input.column_name,
        relationship_id=input.relationship_id,
        command_name=input.command_name,
        term_id=input.term_id,
        product_id=input.product_id,
        document_id=input.document_id,
        section_heading=input.section_heading,
        section_page=input.section_page,
        rls_rule_id=input.rls_rule_id,
        role_id=input.role_id,
        metric_name=input.metric_name,
        agent_name=input.agent_name,  # REQ-2465
        domain_id=input.domain_id,  # REQ-1375 (amended 2026-12-08)
    )


async def _require_assignment_editor(
    info: StrawberryInfo, conn: "Connection", model: Any, tag_row: dict
) -> "MutationResult | None":  # REQ-2208
    """What changing the assignment ``model`` asks, as assignTag asks it: the surface's right, the
    target's domains, a term's curation, and the tag's own right on that object. A target that
    is not there is answered as one."""
    _require_tag_editor(info, model.object_type)
    problem = _assignment_target_problem(model)
    if problem is not None:
        return problem
    refused = await _require_tag_target_domains(info, conn, model)
    if refused is not None:
        return refused
    if model.object_type == "term":
        assert model.term_id is not None
        await _require_term_tagger(info, conn, model.term_id)
    await _require_tag_assignment_right(
        info,
        conn,
        tag_row,
        model.object_type,
        model.table_id,
        model.term_id,
        model.product_id,
        await _rule_domains_of(conn, model),
        model,
    )
    return None


async def _unread_document(
    info: StrawberryInfo, conn: "Connection", document_id: int
) -> "MutationResult | None":  # REQ-2208
    """A cited document must be one the caller reads, as the Library page reads it (its
    domains): one it may not read is answered as one the library does not hold."""
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.reference_library import store
    from provisa.reference_library.retrieve import readable

    document = await store.document(conn, document_id)
    scope = allowed_domains_request(info.context["request"])
    if document is not None and readable(scope, frozenset(document.domains)):
        return None
    return MutationResult(
        success=False,
        message=f"the reference library holds no document {document_id}",
        code="reference_library.not_found",
        params={"documentId": document_id},
    )


def _caller_id(info: StrawberryInfo) -> str | None:
    request = info.context["request"]
    identity = getattr(getattr(request, "state", None), "identity", None)
    return getattr(identity, "user_id", None)


async def _change_citation(
    info: StrawberryInfo,
    tag_id: str,
    assignment: "TagAssignmentInput | None",
    citation: LibraryCitationInput,
    *,
    adding: bool,
) -> MutationResult:  # REQ-2208
    """Add or take off a citation on a tag's definition (``assignment`` None) or on one of its
    assignments, with the right that edits that definition or that assignment."""
    from provisa.core.repositories import tag as tag_repo
    from provisa.reference_library import citations, library

    place = citations.Place(citation.document_id, citation.section_heading, citation.section_page)
    params: dict[str, Any] = {"tag": tag_id, "documentId": citation.document_id}
    if assignment is None:
        _require_tag_editor(info)
    pool = await _get_pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        tag_row = await tag_repo.get(c, tag_id)
        if tag_row is None:
            return MutationResult(
                success=False,
                message=f"Tag {tag_id!r} not found",
                code="schema.tag_not_found",
                params={"tag": tag_id},
            )
        model = None
        if assignment is None:
            _require_tag_definer(info, bool(tag_row["sensitive"]))
        else:
            model = _assignment_model(assignment)
            refused = await _require_assignment_editor(info, c, model, tag_row)
            if refused is not None:
                return refused
            params["objectKey"] = model.object_key()
        refused = await _unread_document(info, c, citation.document_id)
        if refused is not None:
            return refused
        removed = True
        try:
            if model is None and adding:
                await tag_repo.cite_definition(c, tag_id, place, _caller_id(info))
            elif model is None:
                removed = await tag_repo.uncite_definition(c, tag_id, place)
            elif adding:
                await tag_repo.cite_assignment(c, model, place, _caller_id(info))
            else:
                removed = await tag_repo.uncite_assignment(c, model, place)
        except tag_repo.CitationTargetNotFound as missing:
            return MutationResult(
                success=False,
                message=str(missing),
                code="schema.tag_assignment_not_found",
                params=params,
            )
        except library.LibraryRefused as exc:
            return MutationResult(success=False, message=str(exc), code=exc.code, params=params)
    if not adding and not removed:
        return MutationResult(
            success=False,
            message=f"Tag {tag_id!r} does not cite that document or section",
            code="tag.citation_not_found",
            params=params,
        )
    return MutationResult(
        success=True,
        message=f"Tag {tag_id!r} citation {'added' if adding else 'removed'}",
        code="tag.citation_added" if adding else "tag.citation_removed",
        params=params,
    )


async def _rule_domains_of(conn: "Connection", model: Any) -> set[str] | None:  # REQ-2208
    """For a tag on a row rule, the domains the rule decides rows in; None for any other target.
    The target's existence was established by :func:`_require_tag_target_domains`."""
    if model.object_type != "rls_rule":
        return None
    from provisa.api.admin.domain_guard import rule_domains

    return await rule_domains(conn, model.rls_rule_id)


async def _on_columns_term(  # REQ-2145
    conn: "Connection", model: Any
) -> "tuple[Any, MutationResult | None]":
    """A column assignment made ``also_term``, as the assignment of its tag on the column's term
    instead -- or why it may not be: the column is a key (its ref follows its table's Class), or
    it has no term."""
    from provisa.core.repositories import glossary as glossary_repo

    column = f"{model.table_id}.{model.column_name}"
    if await glossary_repo.is_key_column(conn, model.table_id, model.column_name):
        return model, MutationResult(
            success=False,
            message=(
                f"Column {column} is a key: its meaning is its table's class, so a tag for every "
                "column it means goes on no term. Tag the column itself."
            ),
            code="tag.key_column",
            params={"tag": model.tag_id, "column": model.column_name},
        )
    term = await glossary_repo.get_term_by_ref(conn, model.table_id, model.column_name)
    if term is None:
        return model, MutationResult(
            success=False,
            message=f"Column {column} has no glossary term to tag",
            code="tag.column_has_no_term",
            params={"tag": model.tag_id, "column": model.column_name},
        )
    return (
        model.model_copy(
            update={
                "object_type": "term",
                "term_id": term["id"],
                "table_id": None,
                "column_name": None,
            }
        ),
        None,
    )


async def _require_term_tagger(  # REQ-2145
    info: StrawberryInfo, conn: "Connection", term_id: int
) -> None:
    """A tag on a term is curation of the term: the glossary's curation rights, as the glossary's
    own surface asks them."""
    from provisa.api.admin.glossary_router import _require_glossary_rw, _require_term_curatable

    request = info.context["request"]
    _require_glossary_rw(request)
    await _require_term_curatable(conn, term_id, request)


async def _term_tag_refused(  # REQ-2145
    conn: "Connection", model: Any
) -> "MutationResult | None":
    """Why a term may not take the tag (provisa.core.term_tags.refuse_term_tag), or None."""
    from provisa.core.term_tags import TermTagRefused, refuse_term_tag

    try:
        await refuse_term_tag(conn, model.term_id, model.tag_id)
    except TermTagRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


def _tag_move_refusal(refused: Exception) -> "MutationResult":  # REQ-2145
    """A move refused over the tags its columns would lose (tag.move_loses, with each column's
    change), or because a lost tag could not be carried to the term a column moved to."""
    from provisa.core.term_tags import TagLossRefused

    if isinstance(refused, TagLossRefused):
        return MutationResult(
            success=False,
            message=str(refused),
            code=refused.code,
            params={"columns": refused.columns},
        )
    return MutationResult(
        success=False,
        message=str(refused),
        code=getattr(refused, "code"),
        params=getattr(refused, "params"),
    )


async def _covers(conn: "Connection", model: Any) -> int | None:  # REQ-2145
    """For a column, how many other columns its term holds -- those a tag on the term would
    also cover; for a term, how many columns it holds."""
    from provisa.core.repositories import glossary as glossary_repo

    if model.object_type == "term":
        return await glossary_repo.term_column_count(conn, model.term_id)
    if model.object_type != "column":
        return None
    term = await glossary_repo.get_term_by_ref(conn, model.table_id, model.column_name)
    if term is None:
        return 0
    return await glossary_repo.term_column_count(conn, term["id"]) - 1


async def store_tag_assignment(  # REQ-1375, REQ-1377, REQ-1443, REQ-1467
    conn: "Connection", model: Any, tag_row: dict
) -> "MutationResult | None":
    """Put ``model``'s tag on its object, or say why it may not be put there: the tag's own
    rules (a derived tag, its reason, expiry and value policies, what it applies to), then the
    one write. THE writer of a tag assignment: ``assignTag`` calls it once the caller's right
    is established."""
    from provisa.core.nl_timestamp import NlTimestampRefused
    from provisa.core.repositories import tag as tag_repo

    # REQ-1443: a derived tag reports state the table already carries, so assigning it
    # would either duplicate that state or contradict it — the registration is the only
    # way to change it.
    if tag_row["derived"]:
        return MutationResult(
            success=False,
            message=(
                f"Tag {model.tag_id!r} is derived from the object's own registration "
                "and cannot be assigned"
            ),
            code="schema.tag_derived_immutable",
            params={"tag": model.tag_id},
        )
    # REQ-1375: the registry's per-tag field policy governs the assignment fields —
    # a required field refuses absence, a hidden field refuses presence.
    for field_name, value, policy in (
        ("reason", model.reason, tag_row["reason_policy"]),
        ("expires_on", model.expires_on, tag_row["expires_policy"]),
    ):
        if policy == "required" and value is None:
            return MutationResult(
                success=False,
                message=f"Tag {model.tag_id!r} requires {field_name}",
                code="schema.tag_reason_required"
                if field_name == "reason"
                else "schema.tag_expires_required",
                params={"tag": model.tag_id, "field": field_name},
            )
        if policy == "hidden" and value is not None:
            return MutationResult(
                success=False,
                message=f"Tag {model.tag_id!r} does not take {field_name}",
                code="schema.tag_field_hidden",
                params={"tag": model.tag_id, "field": field_name},
            )
    # REQ-1467: the parameter is part of the assignment, and the permitted values are a
    # closed maintainer-owned list. An unlisted value is refused rather than stored: a
    # misspelt "entity:custmoer" indexes the column's values under a type nothing
    # queries, and the empty result reads as absence rather than as the typo it is.
    param = model.tag_param()
    if tag_row["param_policy"] == "required":
        if param is None:
            return MutationResult(
                success=False,
                message=(
                    f"Tag {model.tag_id!r} must be assigned with a value, as {model.tag_id}:<value>"
                ),
                code="schema.tag_param_required",
                params={"tag": model.tag_id},
            )
        permitted = {
            p["value"]
            for p in await tag_repo.list_param_values(cast("Connection", conn), model.tag_id)
        }
        if param not in permitted:
            return MutationResult(
                success=False,
                message=(
                    f"{param!r} is not a permitted value for tag "
                    f"{model.base_tag_id()!r} — choose one of {sorted(permitted)} "
                    "or add it to the tag's value list"
                ),
                code="schema.tag_param_unknown",
                params={"tag": model.base_tag_id(), "value": param},
            )
    elif tag_row["param_policy"] == "optional":
        # REQ-2282: natural_language's names are entities and glossary terms, not a value list.
        refused = await _scan_tag_refusal(cast("Connection", conn), model)
        if refused is not None:
            return refused
    elif param is not None:
        return MutationResult(
            success=False,
            message=f"Tag {model.base_tag_id()!r} does not take a value",
            code="schema.tag_param_not_allowed",
            params={"tag": model.base_tag_id(), "value": param},
        )
    if model.object_type not in list(tag_row["applies_to"] or []):
        return MutationResult(
            success=False,
            message=(f"Tag {model.tag_id!r} does not apply to {model.object_type!r} objects"),
            code="schema.tag_scope_mismatch",
            params={"tag": model.tag_id, "objectType": model.object_type},
        )
    try:
        await tag_repo.assign(cast("Connection", conn), model)
    except NlTimestampRefused as exc:  # REQ-2282 (amended 2026-12-12, NL_TIMESTAMP)
        return MutationResult(success=False, message=str(exc), code=exc.code, params=exc.params)
    return None


async def _scan_tag_refusal(conn: "Connection", model: Any) -> "MutationResult | None":
    """Why a ``natural_language`` assignment may not be made (REQ-2282), or None: each name it
    narrows its scan to is an entity or a glossary term in service, and the column holds text."""
    from sqlalchemy import select

    from provisa.core.schema_org import glossary_terms
    from provisa.entities import store as entity_store
    from provisa.entities.text.builtin import TYPES as builtin_text_types
    from provisa.entities.text.scope import ScopeRefused, column_type, narrowing, unknown_names
    from provisa.security.masking import is_text_type

    try:
        names = narrowing(model.tag_id)
    except ScopeRefused as exc:
        return MutationResult(
            success=False, message=str(exc), code=exc.code, params={"tag": model.tag_id}
        )
    known = [e["name"] for e in await entity_store.list_entities(conn)]
    # REQ-2282 (amended 2026-12-02): a scan may be narrowed to a type of name found in text.
    known.extend(t.entity for t in builtin_text_types)
    known.extend(
        r.name
        for r in (
            await conn.execute_core(
                select(glossary_terms.c.name).where(glossary_terms.c.retired.is_(False))
            )
        ).fetchall()
    )
    unknown = unknown_names(names, known)
    if unknown:
        return MutationResult(
            success=False,
            message=(
                f"{', '.join(unknown)} is no entity or glossary term: natural_language narrows "
                "its scan to entities and terms by name"
            ),
            code="text_scan.unknown_name",
            params={"tag": model.base_tag_id(), "value": ", ".join(unknown)},
        )
    if model.object_type == "column":
        data_type = await column_type(conn, model.table_id, model.column_name)
        if data_type is None or not is_text_type(data_type):
            return MutationResult(
                success=False,
                message=(
                    f"natural_language marks prose; column {model.column_name!r} is "
                    f"{data_type or 'of no recorded type'}"
                ),
                code="text_scan.not_text",
                params={"tag": model.base_tag_id(), "column": model.column_name},
            )
    return None


async def _embedding_follows_tag(model: Any, *, assigned: bool) -> None:  # REQ-2282, REQ-427
    """Tagging a column ``natural_language`` declares its embedding companion; removing the tag
    drops it (``provisa.vector.text_runtime``)."""
    from provisa.entities.text.scope import SCAN_TAG

    if model.base_tag_id() != SCAN_TAG or model.object_type != "column":
        return
    from provisa.api.app import state
    from provisa.vector.text_runtime import tag_changed

    assert model.table_id is not None and model.column_name is not None
    await tag_changed(state, model.table_id, model.column_name, assigned=assigned)


class _AssignRefused(Exception):
    """Carries a refusal out of the assignment's transaction, rolling it back."""

    def __init__(self, result: MutationResult) -> None:
        super().__init__(result.message)
        self.result = result


async def _store_with_citations(  # REQ-2208
    info: StrawberryInfo,
    conn: "Connection",
    model: Any,
    tag_row: dict,
    cited: "list[LibraryCitationInput] | None",
) -> "MutationResult | None":
    """The assignment and, when ``cited`` is given, the whole set of its citations, in one
    transaction: a citation the library refuses (no such document, no such section) leaves
    neither the assignment nor any citation written."""
    from provisa.core.repositories import tag as tag_repo
    from provisa.reference_library import citations, library

    try:
        async with conn.transaction():
            refused = await store_tag_assignment(conn, model, tag_row)
            if refused is not None:
                raise _AssignRefused(refused)
            if cited is not None:
                places = [
                    citations.Place(c.document_id, c.section_heading, c.section_page) for c in cited
                ]
                await tag_repo.replace_assignment_citations(conn, model, places, _caller_id(info))
    except _AssignRefused as stopped:
        return stopped.result
    except tag_repo.TechnicalBuiltIn as exc:  # REQ-1375 (amended 2026-12-08)
        return MutationResult(success=False, message=str(exc), code=exc.code, params=exc.params)
    except library.LibraryRefused as exc:
        return MutationResult(
            success=False,
            message=str(exc),
            code=exc.code,
            params={"tag": model.tag_id, "objectKey": model.object_key()},
        )
    return None


async def _refresh_config_tags() -> None:  # REQ-1373/1377
    """The DB is the source of truth for tags; mirror it into state.config for consumers
    (metadata export builder) that read the in-memory config."""
    from provisa.api.app import state
    from provisa.core.models import TagAssignment as TagAssignmentModel
    from provisa.core.repositories import tag as tag_repo

    if state.config is None:
        return
    pool = await _get_pool()
    async with pool.acquire() as conn:
        tag_rows = await tag_repo.list_all(cast("Connection", conn))
        assignment_rows = await tag_repo.list_assignments(cast("Connection", conn))
    state.config.tags = [tag_repo.as_model(r) for r in tag_rows]
    state.config.tag_assignments = [
        TagAssignmentModel(
            tag_id=r["tag_id"],
            object_type=r["object_type"],
            source_id=r["source_id"],
            table_id=r["table_id"],
            column_name=r["column_name"],
            relationship_id=r["relationship_id"],
            command_name=r["command_name"],
            table_ref=r["table_ref"],
            term_id=r["term_id"],  # REQ-2145
            term=r["term"],
            product_id=r["product_id"],  # REQ-1634
            rls_rule_id=r["rls_rule_id"],  # REQ-2208
            rls_rule=r["rls_rule"],
            role_id=r["role_id"],
            metric_name=r["metric_name"],
            agent_name=r["agent_name"],  # REQ-2465
            domain_id=r["domain_id"],  # REQ-1375 (amended 2026-12-08)
            reason=r["reason"],
            expires_on=r["expires_on"],
        )
        for r in assignment_rows
    ]


def _validate_load_protection(
    load_protected: bool | None,
    off_peak_window: str | None,
    cache_ttl: int | None,
    change_signal: str | None,
    who: str,
) -> "MutationResult | None":  # REQ-1141
    """Enforce the REQ-1141 ≥1-gate rule for a load-protected target. Returns a failing
    MutationResult when load protection is on but no gate is armed, else None."""
    if not load_protected:
        return None
    armed = (
        bool(off_peak_window) or cache_ttl is not None or (change_signal in ("probe", "ttl_probe"))
    )
    if not armed:
        return MutationResult(
            success=False,
            message=(
                f"{who}: load protection requires at least one refresh gate — set an off-peak "
                "window, a cache_ttl cadence, or a probing change_signal (probe/ttl_probe)"
            ),
            code="schema.load_protection_gate_required",
            params={"who": who},
        )
    return None


def _engine_name() -> str:
    """The federation engine the acting org runs on."""
    from provisa.api.app import state

    return state.federation_engine.name


def _validate_source_load_management(input: SourceInput) -> "MutationResult | None":  # REQ-1909
    """The "Load Management and Timeliness" panel's source settings, validated at write time by the
    same rules the config loader and the query path apply: a known change_signal (REQ-929), a
    non-negative cache_ttl, a live cap of at least 1 (REQ-1909), a sentinel URL with a supported
    scheme (REQ-1148), a freshness gate the source's signal can build (REQ-860), a parseable
    off-peak window (REQ-1141), and at least one refresh gate when load protected (REQ-1141).
    Returns a failing MutationResult naming the rule, else None."""
    from provisa.core.change_signal import resolve as _resolve_signal
    from provisa.core.change_signal import source_change_signal

    def _fail(code: str, message: str) -> MutationResult:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {message}",
            code=code,
            params={"source": input.id},
        )

    try:
        _resolve_signal(None, input.change_signal)
    except ValueError as e:
        return _fail("schema.invalid_change_signal", str(e))
    # REQ-1907/REQ-929: a push source type cannot be polled — an explicit non-push change_signal is
    # refused by name (an unset one resolves to the type's push signal, applied at model build).
    try:
        source_change_signal(input.type, input.change_signal)
    except ValueError as e:
        return _fail("schema.change_signal_not_push", str(e))
    from provisa.core.change_signal import native_signal_refusal

    _no_receiver = native_signal_refusal(input.type, input.change_signal)
    if _no_receiver is not None:
        return MutationResult(
            success=False,
            message=f"Source {input.id!r}: {_no_receiver}",
            code="schema.change_signal_no_receiver",
            params={"source": input.id, "type": input.type, "signal": input.change_signal},
        )
    # A mail source's tables have no probe query of their own: a probing signal on the source
    # is honoured only by the kind's own check for changes, once that is wired
    # (probes.LOADER_PROBE_TYPES). Until then it is refused by name rather than saved and
    # never asked.
    from provisa.core import mail_platforms
    from provisa.events.probes import LOADER_PROBE_TYPES

    if (
        input.change_signal in ("probe", "ttl_probe")
        and input.type in mail_platforms.source_types()
        and input.type not in LOADER_PROBE_TYPES
    ):
        return MutationResult(
            success=False,
            message=(
                f"Source {input.id!r}: a {input.type} source cannot yet be checked for changes, "
                f"so change_signal {input.change_signal!r} would never be asked; use ttl"
            ),
            code="schema.change_signal_not_honoured",
            params={"source": input.id, "type": input.type, "signal": input.change_signal},
        )
    from provisa.core.cache_ttl import cache_ttl_refusal  # REQ-2031

    _ttl_err = cache_ttl_refusal(input.cache_ttl)
    if _ttl_err is not None:
        return _fail("schema.invalid_cache_ttl", _ttl_err)
    if input.max_live_concurrency is not None and input.max_live_concurrency < 1:
        return _fail(
            "schema.max_live_concurrency_invalid",
            "max_live_concurrency must be 1 or more (leave it empty for no cap; to stop live "
            "reads use replicate 0 (always) or load_protected)",
        )
    from provisa.federation.connector_duckdb import PG_FORK_TYPES

    # REQ-2488: a fork read through the postgres scanner has its pool sized as PostgreSQL's.
    if (input.type == "postgresql" or input.type in PG_FORK_TYPES) and _engine_name() == "duckdb":
        # REQ-1909: the DuckDB engine divides the cap over the workers' connection pools, so a cap
        # below the worker count is refused here, at save, rather than at the next attach.
        from provisa.federation.connector_duckdb import PoolCapBelowWorkers, pg_pool_max_connections

        try:
            pg_pool_max_connections(input.id, input.max_live_concurrency)
        except PoolCapBelowWorkers as e:
            return _fail("schema.max_live_concurrency_below_workers", str(e))
    if input.sentinel_path:
        from provisa.events.sentinel_probe import applies_to, build_sentinel_probe

        if not applies_to(input.type):
            return MutationResult(
                success=False,
                message=(
                    f"Source {input.id!r}: a {input.type} source has no sentinel: nothing of "
                    "yours produces its data and could mark a change, or the source is not probed"
                ),
                code="schema.sentinel_path_not_applicable",
                params={"source": input.id, "type": input.type},
            )
        try:
            build_sentinel_probe(input.sentinel_path)
        except ValueError as e:
            return _fail("schema.invalid_sentinel_path", str(e))
    if input.freshness_gate:
        from types import SimpleNamespace

        from provisa.freshness.source_gate import source_strategy

        try:
            source_strategy(
                cast(
                    Any,
                    SimpleNamespace(
                        id=input.id, change_signal=input.change_signal, cache_ttl=input.cache_ttl
                    ),
                )
            )
        except ValueError as e:
            return _fail("schema.invalid_freshness_gate", str(e))
    window_err = _parsed_off_peak(input.off_peak_window, input.off_peak_tz)
    if window_err is not None:
        return window_err
    return _validate_load_protection(
        input.load_protected, input.off_peak_window, input.cache_ttl, input.change_signal, input.id
    )


def _snapshot_load_protection_conflict(
    load_protected: bool | None,
    off_peak_window: str | None,
    business_key: list[str] | None,
) -> bool:  # REQ-1170
    """True when load protection (off-peak window) AND snapshotting are both configured on one
    table — their timing can fight (a snapshot boundary may fall outside the off-peak window), so
    the caller emits a WARNING (not a block)."""
    return bool((load_protected or off_peak_window) and business_key)


def _parsed_off_peak(off_peak_window: str | None, tz: str) -> "MutationResult | None":  # REQ-1141
    """Validate an off-peak window spec at write time; returns a failing MutationResult on a
    malformed spec/zone, else None (no silent default window)."""
    if off_peak_window is None:
        return None
    from provisa.federation.scheduled_refresh import parse_off_peak_window

    try:
        parse_off_peak_window(off_peak_window, tz)
    except (ValueError, KeyError) as e:  # ZoneInfoNotFoundError subclasses KeyError
        return MutationResult(
            success=False,
            message=f"invalid off-peak window: {e}",
            code="schema.invalid_off_peak_window",
            params={"error": client_text(str(e))},
        )
    return None


def _refuse_invalid_profiler(
    source_id: str, source_type: str, mapping: dict
) -> MutationResult | None:  # REQ-1934
    """A Data Profiler source's settings must describe a schedule and a run default."""
    if source_type != "data_profiler":
        return None
    from provisa.profiler.source import profiler_settings

    try:
        profiler_settings(source_id, mapping)
    except ValueError as exc:
        return MutationResult(
            success=False,
            message=str(exc),
            code="schema.profiler_invalid",
            params={"source": source_id},
        )
    return None


async def _refuse_over_source_limit(source_id: str) -> MutationResult | None:  # REQ-1513
    """Refuse a NEW source the org's plan has no room for, or None when there is room.

    The ceiling is the one the Billing page prints on the plan card, so the number an administrator
    chose the plan for is the number enforced here. Only a source the org does not already hold is
    tested: ``create_source`` is an upsert, and editing the connection details of a source that is
    already registered adds nothing to the count.

    None on a self-hosted deployment — there is no subscription, so there is no ceiling (REQ-1513).
    """
    from provisa.api.app import state
    from provisa.core.request_context import require_current_org
    from provisa.core.commerce import source_limit_for_org
    from provisa.core.repositories import source as source_repo

    org_id = require_current_org()
    limit = await source_limit_for_org(state, org_id)
    if limit is None:
        return None
    max_sources, plan = limit
    pool = await _get_pool()
    async with pool.acquire() as conn:
        if await source_repo.get(conn, source_id) is not None:
            return None
        held = await source_repo.count_billable(conn)
    if held < max_sources:
        return None
    return MutationResult(
        success=False,
        message=(
            f"This organization holds {held} of the {max_sources} data sources its {plan} plan "
            f"admits. Change the plan on the Billing page, or remove a source."
        ),
        code="schema.source_limit_reached",
        params={"source": source_id, "held": str(held), "limit": str(max_sources), "plan": plan},
    )


def _control_plane_source_refusal(input: SourceInput) -> MutationResult | None:  # REQ-2387
    """The refusal of a PostgreSQL source that is the control plane's own database reached with
    its login, or None. Called inside the org's vault, where the form's references resolve."""
    if input.type != "postgresql":
        return None
    from provisa.core.config_loader import control_plane_login, control_plane_source_refusal

    refusal = control_plane_source_refusal(
        control_plane_login(),
        input.id,
        input.type,
        input.host,
        input.port,
        input.database,
        input.username,
    )
    if refusal is None:
        return None
    return MutationResult(
        success=False,
        message=f"Source {input.id!r}: {refusal}",
        code="schema.source_is_control_plane",
        params={"source": input.id},
    )


def source_setting_null(setting: str) -> MutationResult:
    return MutationResult(
        success=False,
        message=f"{setting} cannot be null: leave it out to keep what the source has",
        code="schema.source_setting_null",
        params={"setting": setting},
    )


def _refuse_soda_on_hosted_plane(source_type: str) -> MutationResult | None:  # REQ-1725
    """Refuse a ``soda`` source on the operator-hosted plane, or None elsewhere.

    soda-core is Elastic License 2.0, which prohibits offering it to third parties as a hosted or
    managed service (config/capabilities.yaml's ``cloud_eligible: false`` on the ``soda`` option
    documents this, but nothing read that field — the Sources form never lists ``soda`` as an
    option, so it was unreachable there, but ``create_source`` itself took the type from any
    caller, API clients included, with no check at all). ``commerce.enabled()`` is the same
    self-hosted-vs-hosted signal REQ-1469's ``/auth/me`` billing flag and REQ-1513's source-limit
    gate both use — the commercial plugin is mounted only on the plane this license bars soda
    from. A self-hosted or desktop install, where the plugin is absent, is unaffected.
    """
    if source_type != "soda":
        return None
    from provisa.core.commerce import enabled as commerce_enabled

    if not commerce_enabled():
        return None
    return MutationResult(
        success=False,
        message=(
            "Soda (external data quality) is not offered on this hosted platform — its "
            "Elastic License 2.0 terms prohibit offering it as a hosted or managed service. "
            "Great Expectations (Apache 2.0) covers the same checker pattern."
        ),
        code="schema.source_type_not_hosted",
        params={"type": source_type},
    )


def _residency_refusal(
    info,
    what: str,
    before: object,  # object-ok: a region or residency.CREATED
    after: str | None,
) -> MutationResult | None:  # REQ-1921
    """The refusal of a region change the caller's data_residency grant does not cover, naming
    the value; None when it may be made (``capabilities.require_residency_change``)."""
    from provisa.api.admin.capabilities import require_residency_change
    from provisa.security.residency import ResidencyRefused

    try:
        require_residency_change(info, what, before, after)
    except ResidencyRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


async def _delete_source(id: str, reader: "DependentsReader") -> MutationResult:
    """Delete source ``id`` (the deleteSource mutation, its capability already checked); a
    refusal names only what ``reader`` may read (REQ-2152)."""
    from provisa.core.repositories import source as source_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        _kind = await source_repo.get(cast("Connection", conn), id)
    if _kind is not None and _kind["type"] == "servicenow":
        # REQ-1954: its APIs' OpenAPI source goes first, and a dependent of that one stops
        # the ServiceNow source's deletion too.
        from provisa.openapi.servicenow import companion_id

        _companion = await _delete_source(companion_id(id), reader)
        if not _companion.success and _companion.code != "schema.source_not_found":
            return _companion
    from provisa.federation.pgwire_replica import deleting

    # REQ-1824: from here until the source is gone, no server is started for it -- an index
    # walk, an attach pass or a discovery call asking mid-delete would start one after its
    # server was stopped, and nothing would ever stop that one.
    with deleting(id):
        return await saved_to_its_end(_delete_source_row(id, reader, pool))


async def _delete_source_row(id: str, reader: "DependentsReader", pool) -> MutationResult:
    """The deletion of source ``id`` once its companion is gone (``_delete_source``)."""
    from provisa.core.repositories import source as source_repo
    from provisa.api.app import state

    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        # REQ-1695: read the reference before the row goes, so the vault entry it names can be
        # removed with it. A source whose credential outlived it is a credential nothing owns.
        _existing = await source_repo.get(_conn, id)
        try:
            deleted = await source_repo.delete(_conn, id)
        except source_repo.SourceDeleteRefused as refused:
            from provisa.api.admin.read_rights import refusal

            # REQ-2152: only the dependents the caller may read, never how many.
            _said, _named = await refusal(_conn, reader, refused)
            # REQ-1918: nothing is removed; every dependent is named.
            return MutationResult(
                success=False,
                message=_said,
                code=(
                    "schema.source_has_dependents"
                    if refused.reason == "dependents"
                    else "schema.source_is_system"
                ),
                params={
                    "source": id,
                    "dependents": _named,
                },
            )
    if deleted:
        assert _existing is not None  # delete reported a row, so get found one
        from provisa.api.org_runtime import count_source_moves

        await count_source_moves(state, pool, id)  # REQ-1914: before its connections go
        # A catalog walk still reading the source ends before its catalog goes: left running,
        # it failed on the source the org no longer has.
        # REQ-1824: cancelled, not waited for -- a walk inside an adapter read ends only once
        # the read answers, minutes on a server still starting.
        from provisa.discovery.catalog_cache import stop_indexing

        stop_indexing(id)
        # REQ-1914: each remote's registration of it, of whichever kind.
        for _registrations in (
            state.graphql_remote_sources,
            state.grpc_remote_sources,
            state.openapi_specs,
        ):
            _registrations.drop(id)
        # REQ-1730: was never called here at all — see _drop_source_on_engine's own comment for
        # the exact orphaned-catalog accumulation this closes. It blocks this request's own
        # thread (REQ-1882) while a server stops; no other request waits on it.
        # Its catalog name stays until the rebuild takes the source's rows and tables with it
        # (model_reload.reconcile_sources): until then the model in force still lists them, and an
        # engine's walk of that model, made for a build of any other table, names each by it.
        _drop_source_on_engine(state, id)
        from provisa.core import source_uploads

        if _existing["type"] in source_uploads.UPLOAD_TYPES:  # REQ-1997: its upload goes too
            source_uploads.remove(id)
        await _rebuild_schemas()
        if _existing["type"] == "data_profiler":  # REQ-1934: its schedule goes with it
            from provisa.api.admin.schema_mutation_ops import reschedule_org_triggers

            await reschedule_org_triggers()
        # REQ-1984, REQ-1993, REQ-2200, REQ-2267: its workers, its sidecar and its built-in code go.
        if _existing["type"] in ATTACHED_CODE_TYPES:
            from provisa.codesource.builtin_folders import remove_deleted
            from provisa.codesource.source import forget
            from provisa.core.request_context import active_env, require_current_org
            from provisa.federation.codehost_connectors import forget_source, named_code

            def _planes():
                assert state.admin_db is not None and state.model_db is not None
                return state.admin_db, state.model_db

            org_id = require_current_org()
            forget(id)
            forget_source(org_id, active_env(), id)
            await remove_deleted(org_id, id, _planes, named_code(org_id))
        return MutationResult(
            success=True,
            message=f"Source {id!r} deleted",
            code="schema.source_deleted",
            params={"source": id},
        )
    return MutationResult(
        success=False,
        message=f"Source {id!r} not found",
        code="schema.source_not_found",
        params={"source": id},
    )


async def _publish_new_source(
    info: StrawberryInfo, input: SourceInput
) -> MutationResult | None:  # REQ-2113, REQ-2006
    """Rebuild the schemas once for a source just created, with its table when one was asked
    for. Registering that table ends in a rebuild of its own, and typing it from the file needs
    none first: a Save paid for both, the longest steps it has. What keeps the source from being
    answered as saved is returned, as :func:`_register_table_from_file` says it."""
    if not input.register_table_from_file:
        await _rebuild_schemas()
        return None
    try:
        said = await _register_table_from_file(info, input)
    except BaseException:
        # The source stands, whatever became of its table.
        await _rebuild_schemas()
        raise
    if said is not None:
        await _rebuild_schemas()
    return said


async def _publish_and_index(
    info: StrawberryInfo, input: SourceInput, pool
) -> MutationResult | None:  # REQ-464, REQ-2267
    """Publish a source just created (:func:`_publish_new_source`), then start its catalog index.

    The index walks the source as that build published it: a code source's tables are its code's
    ``@table`` functions, read through the registry the build names it in. Walked before the
    build, the registry of the previous schema version had no such source, the walk fell to the
    engine's attach, and the attach of a dev-mode code source the build had not named raised
    (``CodeHost.dev_source``). A draft table that raised leaves the source rebuilt for, so it is
    indexed then too."""
    from provisa.api.app import state

    try:
        return await _publish_new_source(info, input)
    finally:
        _fire_catalog_indexing(state, pool, input)


def _column_alias(column: str) -> str | None:  # REQ-194
    """The alias the Register Table form gives a new table's column by default: its snake-case
    name (naming.ts toSnakeCase), or None where the column is already named so."""
    alias = apply_convention(column, "snake")
    return alias if alias != column else None


def default_table_input(
    source_id: str,
    domain_id: str,
    schema_name: str,
    table_name: str,
    columns: list[AvailableColumnType],
) -> TableInput:
    """What the Register Table form gives a new table by default: every role sees each column,
    in domain scope (REQ-1959), unmasked, aliased snake_case where its name is not."""
    from provisa.api.admin._left_out import register_left_out
    from provisa.api.app import state

    roles = sorted(state.roles or {})
    table = TableInput(
        source_id=source_id,
        domain_id=domain_id,
        schema_name=schema_name,
        table_name=table_name,
        columns=[
            ColumnInput(
                name=c.name,
                visible_to=roles,
                alias=_column_alias(c.name),
                data_type=c.data_type,
                description=c.comment,
                # REQ-1986: a parameter is registered as the source describes it.
                native_filter_type=c.native_filter_type,
                native_filter_required=c.native_filter_required,
            )
            for c in columns
        ],
    )
    register_left_out(table)
    return table


async def _register_table_from_file(
    info: StrawberryInfo, input: SourceInput
) -> MutationResult | None:  # REQ-2113
    """A single-file CSV or Parquet source's table, set up with the source and live on
    registration (REQ-1921): named after the source and typed from its file as Register Table
    proposes it, every role seeing every column. None
    when it is set up; else the source stands and why its table was not set up is said."""
    from provisa.api.admin.schema_query import resolve_available_columns_metadata
    from provisa.core.source_downloads import DOWNLOAD_TYPES

    def _without(reason: str) -> MutationResult:
        return MutationResult(
            success=True,
            message=f"Source {input.id!r} created; its table was not set up: {reason}",
            code="schema.source_created_without_table",
            params={"source": input.id, "reason": reason},
        )

    if input.type not in DOWNLOAD_TYPES:
        return _without(f"a {input.type} source has no single table to set up")
    if not input.table_domain_id:
        return _without("no domain was chosen for it")
    columns = await resolve_available_columns_metadata(input.id, "main", input.id)
    if not columns:
        return _without("its file has no columns")
    table = default_table_input(input.id, input.table_domain_id, "main", input.id, columns)
    result = await Mutation().register_table(info, table)  # pyright: ignore[reportCallIssue]
    return None if result.success else _without(result.message)


def _source_not_found(source_id: str) -> MutationResult:
    return MutationResult(
        success=False,
        message=f"Source {source_id!r} not found",
        code="schema.source_not_found",
        params={"source": source_id},
    )


def _step_refusal(
    info: StrawberryInfo, what: str, region: str | None, *, withdrawing: bool
) -> MutationResult | None:  # REQ-1921
    """The refusal of a step of a move between regions the caller's data_residency grant does
    not cover, naming the value; None when it may be taken (``capabilities.require_residency_step``)."""
    from provisa.api.admin.capabilities import require_residency_step
    from provisa.security.residency import ResidencyRefused

    try:
        require_residency_step(info, what, region, withdrawing=withdrawing)
    except ResidencyRefused as refused:
        return MutationResult(
            success=False, message=str(refused), code=refused.code, params=refused.params
        )
    return None


def _put_back_needs_region(what: str) -> MutationResult:  # REQ-1921
    return MutationResult(
        success=False,
        message=f"putting back {what} names a region: give region, or null for no region",
        code="schema.put_back_needs_region",
        params={"object": what},
    )


def _region_refused(refused: ValueError, params: dict) -> MutationResult:
    return MutationResult(
        success=False,
        message=str(refused),
        code="schema.region_refused",
        params={**params, "reason": str(refused)},
    )


async def _set_table_region(
    info: StrawberryInfo, table_id: int, region: str | None
) -> MutationResult:  # REQ-1921
    """The setTableRegion mutation: refused for a table derived from a function (REQ-1986)."""
    from provisa.core.repositories import region as region_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        _row = await conn.execute_core(
            select(registered_tables).where(registered_tables.c.id == table_id)
        )
        row = _row.fetchone()
        if row is None:
            return MutationResult(
                success=False,
                message=f"Table {table_id} not found",
                code="schema.table_not_found",
                params={"table": table_id},
            )
        require_capability(info, "table_registration", domain_id=row.domain_id)
        from provisa.api.admin._function_table import derived_region_refusal

        _derived = await derived_region_refusal(conn, dict(row._mapping))
        if _derived is not None:  # REQ-1986: the derived table has its function's region
            _function, _why = _derived
            return MutationResult(
                success=False,
                message=_why,
                code="schema.table_region_from_function",
                params={"table": row.table_name, "name": _function},
            )
        refused_here = _residency_refusal(info, f"table {row.table_name}", row.region, region)
        if refused_here is not None:
            return refused_here
        try:
            name = await region_repo.set_table_region(conn, table_id, region)
        except ValueError as refused:
            return MutationResult(
                success=False,
                message=str(refused),
                code="schema.region_refused",
                params={"table": table_id, "region": region, "reason": str(refused)},
            )
    await _rebuild_schemas()
    return MutationResult(
        success=True,
        message=f"region of table {name!r} set to {region or 'none'}",
        code="schema.table_region_set",
        params={"table": table_id, "region": region},
    )


async def _set_table_withdrawn(
    info: StrawberryInfo, table_id: int, withdrawn: bool, region: str | None
) -> MutationResult:  # REQ-1921
    """Withdraw the table ``table_id``, or put it back into ``region``: one action each, guarded
    by the right that edits it (table registration in its domain) and, on a platform that
    declares regions, by the caller's data_residency grant -- withdrawing needs the region the
    table is in covered, putting back the region named. So a move between regions passes through
    withdrawn, by a holder for each region; nothing is held or read anywhere in between."""

    from provisa.api.admin.code_resolver import held_by_set
    from provisa.core import model_change, model_uri
    from provisa.core.repositories import region as region_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = (
            await conn.execute_core(
                select(
                    registered_tables.c.domain_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                    registered_tables.c.alias,
                    registered_tables.c.materialize,
                    registered_tables.c.code_resolver,
                    registered_tables.c.region,
                    registered_tables.c.withdrawn,
                ).where(registered_tables.c.id == table_id, registered_tables.c.retired.is_(False))
            )
        ).fetchone()
        if row is None:
            return MutationResult(
                success=False,
                message=f"Table {table_id} not found",
                code="schema.table_not_found",
                params={"table": table_id},
            )
        _held = held_by_set(dict(row._mapping), "table", row.table_name)  # REQ-2249
        if _held is not None:
            return _held
        require_capability(info, "table_registration", domain_id=row.domain_id)
        _unread = await _table_unread(info, table_id)  # REQ-2152
        if _unread is not None:
            return _unread
        from provisa.api.admin._function_table import derived_state_refusal

        _derived = await derived_state_refusal(conn, dict(row._mapping))
        if _derived is not None:  # REQ-1986: the derived table has its function's state
            _function, _why = _derived
            return MutationResult(
                success=False,
                message=_why,
                code="schema.table_state_from_function",
                params={"table": row.table_name, "name": _function},
            )
        if not withdrawn and not row.withdrawn:
            # Putting back names a region: a table in production is moved by setTableRegion.
            return MutationResult(
                success=False,
                message=f"table {row.table_name!r} is not withdrawn",
                code="schema.table_not_withdrawn",
                params={"table": row.table_name},
            )
        what = f"table {row.table_name}"
        refused = _step_refusal(
            info, what, row.region if withdrawn else region, withdrawing=withdrawn
        )
        if refused is not None:
            return refused
        model_change.name(  # REQ-1524
            "withdraw" if withdrawn else "put back",
            model_change.uri(model_uri.named_table_uri, row.domain_id, row.alias or row.table_name),
        )
        async with conn.transaction():
            if not withdrawn:
                try:
                    await region_repo.set_table_region(conn, table_id, region)
                except ValueError as refused_region:
                    return _region_refused(refused_region, {"table": table_id, "region": region})
            await table_repo.update_values(conn, table_id, {"withdrawn": withdrawn})
    await _rebuild_schemas()
    if not withdrawn and row.materialize:
        # Put back: a materialized view is built now, as a newly saved one is.
        from provisa.api.admin.schema_common import activate_view_mv

        await activate_view_mv(row.schema_name, row.table_name)
    return MutationResult(
        success=True,
        message=f"table {row.table_name!r} {'withdrawn' if withdrawn else 'put back'}",
        code="schema.table_withdrawn" if withdrawn else "schema.table_put_back",
        params={"table": row.table_name},
    )


def _reached(input: Any, password_ref: str) -> Any:  # a codesource.builtin.Reached, or None
    """REQ-2486, REQ-2487: where a source being saved is reached, of a type whose built-in code
    is written from it (Trino, Elasticsearch; REQ-2491: Pinot, its broker named in its
    federation hints, gRPC, its namespace, TLS and import paths in them, and Qdrant, Neo4j
    and SPARQL, checked at their save); None for another."""
    from provisa.codesource.builtin import reached_of

    row = {
        "host": input.host,
        "port": input.port,
        "database": input.database,
        "username": input.username,
        "password_ref": password_ref,
        "federation_hints": _federation_hints_from_input(input),
    }
    return reached_of(input.type, row)


async def _set_source_withdrawn(
    info: StrawberryInfo, source_id: str, withdrawn: bool, region: str | None
) -> MutationResult:  # REQ-1921
    """Withdraw the source ``source_id``, or put it back into ``region``: one action each,
    guarded by the right that edits it (source registration) and, on a platform that declares
    regions, by the caller's data_residency grant, as a table's (:func:`_set_table_withdrawn`).
    Every worker's engine detaches or attaches it when its model reload reads the row
    (model_reload.reconcile_sources), this one's included."""
    from provisa.core.models import BUILT_IN_SOURCE_IDS
    from provisa.core.repositories import region as region_repo
    from provisa.core.repositories import source as source_repo

    require_capability(info, "source_registration")
    if source_id in BUILT_IN_SOURCE_IDS:
        return _source_not_found(source_id)
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await source_repo.get(conn, source_id)
        if row is None or row["retired"]:
            return _source_not_found(source_id)
        if not withdrawn and not row["withdrawn"]:
            # Putting back names a region: a source in production is moved by setSourceRegion.
            return MutationResult(
                success=False,
                message=f"source {source_id!r} is not withdrawn",
                code="schema.source_not_withdrawn",
                params={"source": source_id},
            )
        refused = _step_refusal(
            info,
            f"source {source_id}",
            row["region"] if withdrawn else region,
            withdrawing=withdrawn,
        )
        if refused is not None:
            return refused
        async with conn.transaction():
            if not withdrawn:
                try:
                    await region_repo.set_source_region(conn, source_id, region)
                except ValueError as refused_region:
                    return _region_refused(refused_region, {"source": source_id, "region": region})
            await source_repo.set_withdrawn(conn, source_id, withdrawn)
    await _rebuild_schemas()
    return MutationResult(
        success=True,
        message=f"source {source_id!r} {'withdrawn' if withdrawn else 'put back'}",
        code="schema.source_withdrawn" if withdrawn else "schema.source_put_back",
        params={"source": source_id},
    )


def _single() -> Any:  # REQ-2240
    """The mutation as its resolvers are called from Python: a strawberry field's declared
    signature hides the plain method a bulk delete calls for each row. A new object, as every
    other caller of a resolver from Python makes: strawberry runs a root resolver with no object
    (``self`` is None there)."""
    return Mutation()


@strawberry.type
class Mutation:  # REQ-012, REQ-013, REQ-016, REQ-042
    @strawberry.mutation
    async def detect_jdbc_source(
        self, info: StrawberryInfo, input: JdbcSourceDetectInput
    ) -> JdbcSourceDetectionType:  # REQ-2191
        """Detect, from a JDBC source's form: read-only checks against the connection the
        form describes, on the active engine. Nothing is saved."""
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.admin.jdbc_source_admin import detect
        from provisa.api.app import state

        require_capability(info, "source_registration")
        return await detect(input, state.federation_engine)

    @strawberry.mutation
    async def detect_odata_source(
        self, info: StrawberryInfo, input: ODataSourceDetectInput
    ) -> ODataSourceDetectionType:  # REQ-2192
        """Detect, from an OData source's form: small real requests per table against the
        service the form's URI names, ticking what passed and saying why the rest failed.
        Nothing is saved."""
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.admin.odata_source_admin import detect

        require_capability(info, "source_registration")
        return await detect(input)

    @strawberry.mutation
    async def list_sap_services(
        self, info: StrawberryInfo, input: SapServicesInput
    ) -> list[SapServiceType]:  # REQ-2192, REQ-1923
        """The services an SAP system's catalog service lists, from the SAP source's form, so the
        steward picks the one the source reads. Nothing is saved."""
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.admin.sap_source_admin import list_services

        require_capability(info, "source_registration")
        return await list_services(input)

    @strawberry.mutation
    async def set_servicenow_api(
        self, info: StrawberryInfo, source_id: str, namespace: str, name: str, added: bool
    ) -> MutationResult:
        """Offer one of a ServiceNow instance's APIs through its source's companion OpenAPI
        source, or stop offering it (REQ-1954)."""
        require_capability(info, "source_registration")
        from provisa.api.admin._servicenow_companion import set_api

        try:
            await set_api(source_id, namespace, name, added)
        except LookupError as exc:
            return MutationResult(
                success=False,
                message=str(exc).strip("'\""),
                code="schema.servicenow_api_unknown",
                params={"source": source_id, "api": f"{namespace}/{name}"},
            )
        return MutationResult(
            success=True,
            message=f"{namespace}/{name} {'added to' if added else 'removed from'} {source_id!r}",
            code="schema.servicenow_api_set",
            params={"source": source_id, "api": f"{namespace}/{name}"},
        )

    @strawberry.mutation
    async def set_servicenow_import_set(
        self, info: StrawberryInfo, source_id: str, table_name: str, import_set: str, added: bool
    ) -> MutationResult:
        """Offer a typed insert into one of a ServiceNow instance's import sets through its
        source's companion OpenAPI source, or stop offering it (REQ-1954)."""
        require_capability(info, "source_registration")
        from provisa.api.admin._servicenow_companion import set_import_set

        try:
            await set_import_set(source_id, table_name, import_set, added)
        except LookupError as exc:
            return MutationResult(
                success=False,
                message=str(exc).strip("'\""),
                code="schema.servicenow_import_set_unknown",
                params={"source": source_id, "importSet": import_set},
            )
        return MutationResult(
            success=True,
            message=f"import set {import_set!r} {'added to' if added else 'removed from'} "
            f"{source_id!r}",
            code="schema.servicenow_import_set_set",
            params={"source": source_id, "importSet": import_set},
        )

    @strawberry.mutation
    async def rebuild_schemas(self, info: StrawberryInfo) -> MutationResult:
        """Rebuild in-memory schema from DB state. Useful after external DB changes."""
        require_capability(info, "org_settings")
        await _rebuild_schemas()
        return MutationResult(
            success=True, message="Schemas rebuilt", code="schema.schemas_rebuilt"
        )

    @strawberry.mutation
    async def dry_run_dq_contract(  # REQ-1443 clause 7
        self, info: StrawberryInfo, source_id: str, contract_text: str
    ) -> DqDryRunType:
        """Run a contract against the live table and report the outcomes, landing none.

        A mutation rather than a query because it costs a real scan — a client that refetched it on
        cache invalidation would re-scan the table — but it writes nothing: the checker's rows go
        into the response instead of into the results table. What it proves is the thing a syntax
        check cannot: which governed table the dataset identifier actually resolved to."""
        require_capability(info, "query_development")
        from provisa.api.admin._dq_resolvers import dry_run_contract

        pool = await _get_pool()
        async with pool.acquire() as conn:
            result = await dry_run_contract(
                cast("Connection", conn), source_id=source_id, contract_text=contract_text
            )
        if not result["success"]:
            return DqDryRunType(success=False, message=result["message"])
        return DqDryRunType(
            success=True,
            message=result["message"],
            checker_version=result["checker_version"],
            checks=[DqDryRunCheckType(**c) for c in result["checks"]],
        )

    @strawberry.mutation
    async def run_dq_check_now(  # REQ-1443: "run now and retain" from the DQ check detail
        self,
        info: StrawberryInfo,
        table_id: int | None = None,
        schema_name: str | None = None,
        table_name: str | None = None,
    ) -> MutationResult:
        """Fire a checker table's scan job immediately instead of waiting for its interval. The
        table is named by its registered id, or by schema and table name (refused when more than
        one source registers that name).

        Reuses the scan job the org's scheduler runs every cache_ttl seconds — this does not
        re-scan into the response like the dry run; it appends the scan's rows to the table's
        history, so the DQ check detail shows the new scan beside the earlier ones."""
        require_capability(info, "table_registration")
        from provisa.api.app import state
        from provisa.api.admin._dq_resolvers import run_dq_check_now as _run_now
        from provisa.core.request_context import require_current_org

        # REQ-1266: the scheduler namespaces a scan job's id by the org bound when it was
        # registered (register_org_checkers), and the boot and every request bind theirs, so the
        # bound org names the job this request registered.
        org_id = require_current_org()
        pool = await _get_pool()
        async with pool.acquire() as conn:
            result = await _run_now(
                cast("Connection", conn),
                scheduler=state._scheduler,
                org_id=org_id,
                table_id=table_id,
                schema_name=schema_name,
                table_name=table_name,
            )
        return MutationResult(
            success=result["success"],
            message=result["message"],
            code="dq.run_now" if result["success"] else "dq.run_now_failed",
        )

    @strawberry.mutation
    async def create_calendar(
        self, info: StrawberryInfo, input: "CalendarInput"
    ) -> MutationResult:  # REQ-962
        """Create/replace a versioned snapshot-boundary calendar (REQ-962). Validated by constructing
        the in-memory Calendar (fails loud on a bad base_system/tz/anchor) before it is persisted; a
        rebuild reloads the registry so a periodic MV can resolve it."""
        require_capability(info, "table_registration")
        from provisa.core.repositories import calendar as calendar_repo
        from provisa.events.calendars import InvalidCalendar, calendar_of

        fields = {
            "name": input.name,
            "version": input.version,
            "base_system": input.base_system,
            "tz": input.tz,
            "fiscal_anchor_month": input.fiscal_anchor_month,
            "fiscal_anchor_day": input.fiscal_anchor_day,
            "retail_anchor": input.retail_anchor,
            "week_start": input.week_start,
            "holidays": input.holidays,
            "weekend": input.weekend,
            "day_close": input.day_close or None,
        }
        try:
            # REQ-2120: the one validation every surface declaring a calendar applies.
            cal = calendar_of(fields)
        except InvalidCalendar as e:
            return MutationResult(
                success=False,
                message=str(e),
                code="schema.invalid_calendar",
                params={"error": client_value(e.reason)},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            await calendar_repo.upsert(
                cast("Connection", conn), {**fields, "retail_anchor": cal.retail_anchor}
            )
        return MutationResult(
            success=True,
            message=f"calendar {input.name!r} {input.version} saved",
            code="schema.calendar_saved",
            params={"calendar": input.name, "version": input.version},
        )

    @strawberry.mutation
    async def delete_calendar(self, info: StrawberryInfo, name: str) -> MutationResult:  # REQ-962
        """Delete a snapshot-boundary calendar (all versions) — ONLY when no MV references it. A
        calendar in use MUST NOT be removed (its snapshots would lose their boundary source), so this
        fails loud with the usage count rather than orphaning a periodic MV."""
        require_capability(info, "table_registration")
        from provisa.core.repositories import calendar as calendar_repo

        pool = await _get_pool()
        async with pool.acquire() as conn:
            _conn = cast("Connection", conn)
            try:
                removed = await calendar_repo.delete(_conn, name)
            except calendar_repo.CalendarDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(_conn, reader_for(info), refused)
                return MutationResult(
                    success=False,
                    message=_said,
                    code="schema.calendar_in_use",
                    params={
                        "calendar": name,
                        "dependents": _named,
                    },
                )
        if removed == 0:
            return MutationResult(
                success=False,
                message=f"calendar {name!r} not found",
                code="schema.calendar_not_found",
                params={"calendar": name},
            )
        return MutationResult(
            success=True,
            message=f"calendar {name!r} deleted",
            code="schema.calendar_deleted",
            params={"calendar": name},
        )

    @strawberry.mutation
    async def create_source(
        self, info: StrawberryInfo, input: SourceInput
    ) -> MutationResult:  # REQ-012, REQ-013
        from provisa.api.admin.capabilities import require_capability

        require_capability(info, "source_registration")
        input.note_secrets()
        from provisa.core.models import Source as SourceModel, SourceType as SourceTypeEnum
        from provisa.core.repositories import source as _source_repo
        from provisa.api.admin._connector_values import settle_on_create

        # REQ-2251: a type Provisa seeds the one source of is never registered.
        from provisa.core.source_type_descriptor import seeded_type_refusal

        _seeded = seeded_type_refusal(input.type)
        if _seeded is not None:
            return MutationResult(
                success=False,
                message=_seeded,
                code="schema.source_type_seeded",
                params={"type": input.type},
            )

        # REQ-2221: first, so every rule below judges the values the source will have.
        _connector_refusal = await settle_on_create(input)
        if _connector_refusal is not None:
            return _connector_refusal

        # REQ-1907: a ttl / ttl_probe signal needs a cache_ttl on the source or on each table
        # already registered under this id.
        async with (await _get_pool()).acquire() as _ttl_conn:
            _ttl_refusal = await landing_ttl_refusal(
                _ttl_conn,
                input.id,
                source=SourceTtl(
                    input.change_signal,
                    input.cache_ttl,
                    input.replicate,
                    input.load_protected,
                    input.freshness_gate,
                ),
                source_type=input.type,
                federation_hints=_federation_hints_from_input(input),  # REQ-1867
            )
        if _ttl_refusal is not None:
            return _ttl_refusal

        _limit_refusal = await _refuse_over_source_limit(input.id)
        if _limit_refusal is not None:
            return _limit_refusal

        _load_mgmt_refusal = _validate_source_load_management(input)  # REQ-1909
        if _load_mgmt_refusal is not None:
            return _load_mgmt_refusal
        if carried(input.gql_naming_convention):
            _naming_refusal = naming_refusal(input.gql_naming_convention)
            if _naming_refusal is not None:
                return _naming_refusal
        if input.approval_hook is None:
            return source_setting_null("approvalHook")

        _soda_refusal = _refuse_soda_on_hosted_plane(input.type)
        if _soda_refusal is not None:
            return _soda_refusal
        from provisa.api.app import state as _app_state

        # REQ-1142, REQ-1998: no reader in this deployment: shown when it is added, never at
        # its first query, naming what is missing.
        _unreachable = engine_unreachable(_app_state, input.id, input.type)
        if _unreachable is not None:
            return _unreachable

        from provisa.security.residency import CREATED

        _residency = _residency_refusal(info, f"source {input.id}", CREATED, input.region)
        if _residency is not None:  # REQ-1921
            return _residency

        # A create makes a new source. A definition that is refused is refused for what it is
        # (above); a valid one whose id exists is refused by name, before anything is staged,
        # connected or written. Changing a source, and provisioning it again on another engine,
        # is updateSource.
        async with (await _get_pool()).acquire() as _taken_conn:
            if await _source_repo.get(cast("Connection", _taken_conn), input.id) is not None:
                return MutationResult(
                    success=False,
                    message=f"Source {input.id!r} already exists",
                    code="schema.source_id_taken",
                    params={"source": input.id},
                )

        pool = await _get_pool()
        if input.type == "govdata":
            _err = await _another_govdata_source(pool, input) or await _validate_govdata_api_key(
                input
            )
            if _err is not None:
                return _err

        from provisa.api.app import state
        from provisa.api.org_runtime import count_source_moves
        from provisa.core.secrets_store import bound_to_request_org

        # REQ-012: validate the direct connection before persisting; reject on failure
        # rather than leaving a half-registered source behind a swallowed error.
        # REQ-1695: inside the org's vault, because the form may carry a ``${secret:NAME}`` the
        # operator wrote rather than a literal, and the pool resolves what it was given.
        try:
            async with bound_to_request_org():
                # REQ-1819: BEFORE connection validation — a Kaggle-hinted source's files must
                # exist on disk before _add_source_pool can validate a connection to them. Runs
                # for every path that reaches create_source (this direct call, create_source_now,
                # and a queued propose_source request executed on approval), overwriting
                # input.path with the real staged directory regardless of what the caller sent.
                _kaggle_refusal = await _stage_kaggle_if_needed(input)
                if _kaggle_refusal is not None:
                    return _kaggle_refusal
                # REQ-1960: a Wikipedia source is the files source that crawls it, from here on.
                _wikipedia_refusal = _expand_wikipedia_if_needed(input)
                if _wikipedia_refusal is not None:
                    return _wikipedia_refusal
                # REQ-1923: a Wikidata source is the SPARQL source at the query service.
                _wikidata_refusal = _preset_wikidata_if_needed(input)
                if _wikidata_refusal is not None:
                    return _wikidata_refusal
                # REQ-1923, REQ-2192: an OData source whose hints name a brand (SAP) takes it.
                _brand_refusal = _preset_odata_brand_if_needed(input)
                if _brand_refusal is not None:
                    return _brand_refusal
                # REQ-1923: a Google Workspace source's settings are checked before it exists.
                _workspace_refusal = google_workspace_refusal(
                    input
                ) or await google_workspace_organisation_refusal(input)
                if _workspace_refusal is not None:
                    return _workspace_refusal
                _m365_refusal = microsoft_365_refusal(
                    input
                ) or await microsoft_365_organisation_refusal(input)  # REQ-1923
                if _m365_refusal is not None:
                    return _m365_refusal
                # REQ-2113: a CSV or Parquet source given its file by download has it copied
                # into the org's folder first, so its path names the copy when it is checked.
                _logs_refusal = (
                    await download_source_file(input)
                    or logs_refusal(input)
                    or file_source_path(input)
                    or jdbc_source_refusal(input)  # REQ-2191
                    or spark_source_refusal(input)  # REQ-2272
                    or excel_hints_refusal(input)
                    or files_source_glob_refusal(input)  # REQ-788
                )  # REQ-1996/1997/2113/2096
                if _logs_refusal is not None:
                    return _logs_refusal
                # REQ-2006: a sandbox org's source is checked BEFORE the connection that validates
                # it is opened -- validating it would already reach where it points.
                _egress_refusal = sandbox_destination_refusal(input)
                if _egress_refusal is not None:
                    return _egress_refusal
                # REQ-2387: before the connection that validates it is opened as that login.
                _cp_refusal = _control_plane_source_refusal(input)
                if _cp_refusal is not None:
                    return _cp_refusal
                # REQ-1914: a model read while another source had this id is not its model.
                await count_source_moves(state, pool, input.id)
                await _add_source_pool(state, input)
        except Exception as _conn_err:
            logging.getLogger(__name__).exception(
                "create_source: connection validation failed for %r", input.id
            )
            return MutationResult(
                success=False,
                message=f"Source {input.id!r}: connection validation failed: {_conn_err}",
                code="schema.source_connection_failed",
                params={"source": input.id, "error": client_text(str(_conn_err))},
            )

        from provisa.api.admin._change_feed import source_change_feed_refusal

        async with (await _get_pool()).acquire() as _feed_conn:
            _feed_refusal = await source_change_feed_refusal(_feed_conn, input)  # REQ-1861
        if _feed_refusal is not None:
            return _feed_refusal

        # Each credential is kept as the operator entered it (a value, or a reference they
        # typed) and resolved where it is used.
        _registry_refusal = refuse_registry_settings(input)  # REQ-1951
        if _registry_refusal is not None:
            return _registry_refusal
        password_ref = input.password or ""
        _mapping = _parse_mapping_json(input.mapping_json)
        _profiler_refusal = _refuse_invalid_profiler(input.id, input.type, _mapping)  # REQ-1934
        if _profiler_refusal is not None:
            return _profiler_refusal
        _sparql_refusal = sparql_source_refusal(  # REQ-2138
            input.id, input.type, _mapping, input.host, input.username, password_ref
        )
        if _sparql_refusal is not None:
            return _sparql_refusal
        from provisa.api.admin._code_source_registration import join_connector, record_code

        _join_refusal = await join_connector(input.id, input.type, _mapping)  # REQ-2221
        if _join_refusal is not None:
            return _join_refusal
        # A source created here is given no address of its own: SourceInput carries none (a
        # configuration's is on its row, written into its code at its first build).
        _code_refusal = await record_code(  # REQ-1984, REQ-1993, REQ-2267, REQ-2486
            input.id,
            input.type,
            _mapping,
            input.path,
            base_url=None,
            reached=_reached(input, password_ref),
        )
        if _code_refusal is not None:
            return _code_refusal
        if not _mapping:
            from provisa.dq.registration import is_checker_source_type

            if is_checker_source_type(input.type):
                from provisa.api.admin._dq_registration import checker_mapping

                # The mapping alone holds the password (#276).
                _mapping, password_ref = checker_mapping(input, password_ref), ""
        model = SourceModel(
            id=input.id,
            type=SourceTypeEnum(input.type),
            host=input.host,
            port=input.port,
            database=input.database,
            username=input.username,
            password=password_ref,
            path=input.path,
            description=input.description,
            mapping=_mapping,
            federation_hints=_federation_hints_from_input(input),
            change_signal=input.change_signal,
            load_protected=input.load_protected,  # REQ-1141
            off_peak_window=input.off_peak_window,  # REQ-1141
            off_peak_tz=input.off_peak_tz,  # REQ-1141
            cache_enabled=input.cache_enabled,
            cache_ttl=input.cache_ttl,
            replicate=input.replicate,  # REQ-826
            region=input.region,  # REQ-1921: its new tables' starting region
            max_live_concurrency=input.max_live_concurrency,  # REQ-1909
            sentinel_path=input.sentinel_path,  # REQ-1148
            download_from=input.download_from,  # REQ-2113
            freshness_gate=input.freshness_gate,  # REQ-860
            cdc=await stored_cdc(info, input),  # REQ-1951
            gql_naming_convention=(
                stored_convention(input.gql_naming_convention)
                if carried(input.gql_naming_convention)
                else None
            ),
            approval_hook=input.approval_hook is True,  # REQ-204: off when left out
        )

        # REQ-1531: a source with no allowed list is open to every domain, so opening it to a
        # domain — or to all of them — needs the caller to reach that domain.
        from provisa.api.admin.capabilities import require_reach_of_added_domains

        _named = [d for d in (input.allowed_domains or []) if d.strip()]
        require_reach_of_added_domains(info, None, _named, empty_is_all=True)

        async def _save() -> MutationResult:
            """Store the source, and have this worker and the engine take it up."""
            try:
                _stored_at = await _upsert_source_with_domains(pool, model, input, create=True)
            except _source_repo.SourceIdTaken as taken:
                # Its id was free when judged above and was taken since, by another create of the
                # same source (two devices of one person at once): refused by name, never overwritten.
                await state.source_pools.remove(input.id)
                return MutationResult(
                    success=False,
                    message=str(taken),
                    code="schema.source_id_taken",
                    params={"source": input.id},
                )

            state.source_pools.stored(input.id, _stored_at)  # REQ-1914
            _domains = [d for d in (input.allowed_domains or []) if d.strip()]
            if _domains:
                state.source_allowed_domains[input.id] = _domains
            state.source_types[input.id] = input.type
            # REQ-1757: was hardcoded "" for every dynamically-registered source regardless of type —
            # decide_route's `dialect = decision.dialect or "postgres"` (pgwire/_pipeline.py) then
            # silently fell back to postgres dialect for the DIRECT route of ANY source created here
            # (mariadb/tidb included), compiling ANSI-double-quoted SQL for a MySQL-wire server that
            # rejects it. model.dialect (core/models.py's Source.dialect) is the SAME
            # descriptor-backed property app_loaders.py's config-load path already uses.
            state.source_dialects[input.id] = model.dialect or ""
            if model.federation_hints:
                # Mirrors _populate_source_catalog_names in app_loaders.py: the config path publishes
                # the hints to runtime state, so the dynamic path must too.
                state.source_federation_hints[input.id] = dict(model.federation_hints)

            # Populate the org-scoped catalog name so catalog_for() resolves this source
            # after dynamic creation (mirrors _populate_source_catalog_names in app_loaders.py).
            from provisa.api.app_loaders import catalog_name_for_source

            # The physical catalog is derived from the source id and nothing else — create_catalog
            # (provisa/core/catalog.py:116) names it `_to_catalog_name(source.id)`, and native engines
            # attach by source id too. `input.database` is the *remote* database/tenant the connector
            # talks to, never a catalog name: a SharePoint source puts its Azure tenant GUID there, so
            # deriving the catalog from it recorded `"5d2609cc-…"` for a catalog physically created as
            # `e2e_sharepoint`, and every engine query for the source died on CATALOG_NOT_FOUND.
            # Exceptions: a fixed-catalog warehouse engine (BigQuery/Fabric/Synapse) pins every source
            # to the one warehouse catalog instead; an adapter-fetched source under Trino resolves
            # through Trino's own materialize-store catalog (REQ-1730) — see catalog_name_for_source.
            state.source_catalogs[input.id] = catalog_name_for_source(
                state, input.type, input.id, model.federation_hints
            )

            # Provision on the bound engine (the engine makes a catalog; native engines no-op / attach lazily).
            # REQ-1695: under the org's vault -- the password it registers is now a reference into it.
            async with bound_to_request_org():
                await _synthesize_mapping_dsl_tables(pool, model)
                await _cache_prometheus_label_columns(pool, state, model)
                not_attached = _register_source_on_engine(state, model, input, _stored_at)
                # REQ-1946: a SharePoint or Salesforce source's pgwire server takes its writes on
                # every engine, so it is started here rather than by an engine's attach.
                from provisa.api.data.pgwire_write import start_write_server

                start_write_server(model)
                # An AskAmerica server takes minutes to mount its schemas: started at save too.
                from provisa.federation.pgwire_replica import start_when_saved

                start_when_saved(model)
            await _analyze_source_on_engine(state, pool, model, input)

            if input.type == "servicenow":  # REQ-1954: its APIs' OpenAPI source, kept beside it
                from provisa.api.admin._servicenow_companion import sync_companion

                async with pool.acquire() as _companion_conn:
                    await sync_companion(cast("Connection", _companion_conn), input.id)
            said = await _publish_and_index(info, input, pool)

            if input.type == "data_profiler":  # REQ-1934: its schedule fires on the org's scheduler
                from provisa.api.admin.schema_mutation_ops import reschedule_org_triggers

                await reschedule_org_triggers()
            if said is not None:
                return said
            if not_attached is not None:  # REQ-1914: saved, and told it is not attached
                return not_attached
            async with bound_to_request_org():
                logs_said = await logs_notes(input)
            if logs_said is not None:  # REQ-2451: saved, and told what is wrong with a log
                return logs_said
            return MutationResult(
                success=True,
                message=f"Source {input.id!r} created",
                code="schema.source_created",
                params={"source": input.id},
            )

        return await saved_to_its_end(_save())

    @strawberry.mutation
    async def stage_kaggle_dataset(  # REQ-1780, REQ-1781, REQ-1782
        self, info: StrawberryInfo, token: str, owner: str, ref: str, id_prefix: str
    ) -> KaggleStageResultType:
        """Download+unzip a Kaggle dataset bundle onto local disk (REQ-1780 v1 scope: SQLite
        bundles are rejected whole, not partially staged) and hand back the staged directory.

        (Amended 2026-09-19, one `files` Source per dataset:) registration is deliberately NOT
        done here, same as before, but the caller now creates exactly ONE Source — type `files`,
        `path` = the staged directory — instead of one plain csv/parquet Source per bundle file.
        The `files`/pgwire-file connector already discovers every file in a directory as its own
        table (recursively, REQ-1690), single- or multi-file alike, so there is nothing left for
        this mutation to enumerate: no per-file crawl, no per-column type/name sanitization (the
        naming authority, REQ-471, already guarantees valid identifiers for whatever the Register
        Table form discovers live). [SUPERSEDED by this amendment: the previous version crawled
        the directory here and returned one KaggleStagedFileType per bundle file, each meant to
        become its own plain csv/parquet Source — kept for history; do not implement against it.]
        """
        import re

        from provisa.api.admin.capabilities import require_capability
        from provisa.core.models import _SAFE_ID_PATTERN
        from provisa.kaggle.downloader import UnsupportedKaggleDataset, stage_dataset

        require_capability(info, "source_registration")
        from provisa.core.secrets import resolve_secrets
        from provisa.core.secrets_store import bound_to_request_org

        # The token as typed: a value, or a reference resolved in the org's vault.
        async with bound_to_request_org():
            resolved = resolve_secrets(token, credential=True)
        try:
            staged_root = await stage_dataset(resolved, owner, ref)
        except UnsupportedKaggleDataset as exc:
            return KaggleStageResultType(
                success=False, message=str(exc), directory="", suggested_source_id=""
            )

        suggested_id = id_prefix
        if not _SAFE_ID_PATTERN.match(suggested_id):
            suggested_id = "s_" + re.sub(r"[^a-zA-Z0-9_-]", "_", suggested_id)
        return KaggleStageResultType(
            success=True,
            message=f"staged {owner}/{ref}",
            directory=str(staged_root),
            suggested_source_id=suggested_id,
        )

    @strawberry.mutation
    async def refresh_kaggle_source(  # REQ-1780/1781/1782/1783
        self, info: StrawberryInfo, source_id: str
    ) -> MutationResult:
        """Re-fetch a Kaggle-derived source's dataset in place, with the source's own token. stage_dataset's own contract
        (downloader.py) is idempotent -- re-running it overwrites each file at the SAME directory
        registerSource already points at.

        (Amended 2026-09-19, one `files` Source per dataset:) unlike the pre-amendment plain
        csv/parquet SCAN sources (which re-read the path fresh on every query, no cache to
        invalidate), a `files` source is ATTACHed live through a per-source-id pgwire-file JVM
        server that is started once and cached for the life of the process (REQ-1690). Re-staging
        the directory on disk without also evicting that cache would silently keep serving
        whatever schema the server saw at its first attach — the exact bug `stop_endpoint`
        (pgwire_replica.py) was added THIS SESSION to close for delete+recreate; a refresh needs
        the identical fix. The token is the source's credential field as the operator entered it
        (a value, or a reference they typed), resolved here as at its creation."""
        from datetime import datetime, timezone
        from pathlib import Path

        from provisa.api.admin.capabilities import require_capability
        from provisa.core.repositories import source as source_repo
        from provisa.federation.pgwire_replica import stop_endpoint
        from provisa.kaggle.client import get_dataset_last_updated
        from provisa.kaggle.downloader import UnsupportedKaggleDataset, stage_dataset, staged_mtime

        require_capability(info, "source_registration")

        pool = await _get_pool()
        async with pool.acquire() as conn:
            row = await source_repo.get(cast("Connection", conn), source_id)
        if row is None:
            return MutationResult(
                success=False,
                message=f"Source {source_id!r} not found",
                code="schema.source_not_found",
                params={"source": source_id},
            )
        hints = row.get("federation_hints") or {}
        owner = hints.get("kaggle_owner")
        ref = hints.get("kaggle_ref")
        if not owner or not ref:
            return MutationResult(
                success=False,
                message=f"Source {source_id!r} was not created from a Kaggle dataset "
                "(no kaggle_owner/kaggle_ref recorded)",
                code="schema.not_a_kaggle_source",
                params={"source": source_id},
            )
        from provisa.core.secrets import resolve_secrets
        from provisa.core.secrets_store import bound_to_request_org

        if not row.get("password_ref"):
            return MutationResult(
                success=False,
                message=f"Kaggle dataset {owner}/{ref}: the source holds no Kaggle API token; "
                "add it on the Sources form, where its token is entered",
                code="schema.kaggle_token_missing",
                params={"owner": owner, "ref": ref},
            )
        async with bound_to_request_org():
            token = resolve_secrets(row["password_ref"], credential=True)
        # REQ-1787: skip the re-download (and the pgwire endpoint teardown it would otherwise
        # force) when Kaggle has nothing newer than what's already on disk -- the staged files'
        # own mtime IS the "last refreshed at" record; no separate timestamp needs to be stored.
        staging_root = Path(row["path"]) if row.get("path") else None
        local_mtime = staged_mtime(staging_root) if staging_root else None
        if local_mtime is not None:
            try:
                remote_last_updated = await get_dataset_last_updated(token, owner, ref)
                remote_dt = datetime.fromisoformat(remote_last_updated.replace("Z", "+00:00"))
                local_dt = datetime.fromtimestamp(local_mtime, tz=timezone.utc)
                if remote_dt <= local_dt:
                    return MutationResult(
                        success=True,
                        message=f"{owner}/{ref} already up to date for source {source_id!r}",
                        code="schema.kaggle_source_already_current",
                        params={"source": source_id},
                    )
            except Exception as _check_err:
                logging.getLogger(__name__).warning(
                    "Kaggle lastUpdated check for %r failed, refreshing unconditionally: %s",
                    source_id,
                    _check_err,
                )
        try:
            await stage_dataset(token, owner, ref)
        except UnsupportedKaggleDataset as exc:
            return MutationResult(
                success=False,
                message=str(exc),
                code="schema.kaggle_refresh_failed",
                params={"source": source_id},
            )
        try:
            stop_endpoint(source_id)
        except Exception as _pgwire_err:
            logging.getLogger(__name__).warning(
                "pgwire endpoint teardown for %r failed during Kaggle refresh: %s",
                source_id,
                _pgwire_err,
            )
        return MutationResult(
            success=True,
            message=f"Refreshed {owner}/{ref} for source {source_id!r}",
            code="schema.kaggle_source_refreshed",
            params={"source": source_id},
        )

    @strawberry.mutation
    async def update_source(
        self, info: StrawberryInfo, input: SourceInput
    ) -> MutationResult:  # REQ-012
        from provisa.api.admin.capabilities import require_capability

        require_capability(info, "source_registration")
        input.note_secrets()
        from provisa.core.models import Source as SourceModel, SourceType as SourceTypeEnum
        from provisa.core.repositories import source as source_repo

        # REQ-1725: create_source's gate is not enough on its own — update_source takes a fresh
        # type on every call too, so a source created as something else could retype to soda here.
        _soda_refusal = _refuse_soda_on_hosted_plane(input.type)
        if _soda_refusal is not None:
            return _soda_refusal
        from provisa.api.app import state as _app_state

        # REQ-1142, REQ-1998: no reader in this deployment: shown when it is added, never at
        # its first query, naming what is missing.
        _unreachable = engine_unreachable(_app_state, input.id, input.type)
        if _unreachable is not None:
            return _unreachable
        _load_mgmt_refusal = _validate_source_load_management(input)  # REQ-1909
        if _load_mgmt_refusal is not None:
            return _load_mgmt_refusal
        if carried(input.gql_naming_convention):
            _naming_refusal = naming_refusal(input.gql_naming_convention)
            if _naming_refusal is not None:
                return _naming_refusal
        if input.approval_hook is None:
            return source_setting_null("approvalHook")

        pool = await _get_pool()
        async with pool.acquire() as conn:
            _conn = cast("Connection", conn)
            existing = await source_repo.get(_conn, input.id)
            if existing is None:
                return MutationResult(
                    success=False,
                    message=f"Source {input.id!r} not found",
                    code="schema.source_not_found",
                    params={"source": input.id},
                )
            _ttl_refusal = await landing_ttl_refusal(  # REQ-1907
                _conn,
                input.id,
                source=SourceTtl(
                    input.change_signal,
                    input.cache_ttl,
                    input.replicate,
                    input.load_protected,
                    input.freshness_gate,
                ),
                federation_hints=_federation_hints_from_input(input),  # REQ-1867
            )
            if _ttl_refusal is not None:
                return _ttl_refusal
            from provisa.api.admin._change_feed import source_change_feed_refusal

            _feed_refusal = await source_change_feed_refusal(_conn, input)  # REQ-1861
            if _feed_refusal is not None:
                return _feed_refusal
            _registry_refusal = refuse_registry_settings(input)  # REQ-1951
            if _registry_refusal is not None:
                return _registry_refusal
            # REQ-1960: an edited Wikipedia source's crawl is made again from what was chosen.
            _wikipedia_refusal = _expand_wikipedia_if_needed(input)
            if _wikipedia_refusal is not None:
                return _wikipedia_refusal
            # REQ-1923: an edited Wikidata source keeps its preset.
            _wikidata_refusal = _preset_wikidata_if_needed(input)
            if _wikidata_refusal is not None:
                return _wikidata_refusal
            # REQ-1923, REQ-2192: an edited branded OData source keeps its brand.
            _brand_refusal = _preset_odata_brand_if_needed(input)
            if _brand_refusal is not None:
                return _brand_refusal
            _workspace_refusal = google_workspace_refusal(
                input
            ) or await google_workspace_organisation_refusal(input)  # REQ-1923
            if _workspace_refusal is not None:
                return _workspace_refusal
            _m365_refusal = microsoft_365_refusal(
                input
            ) or await microsoft_365_organisation_refusal(input)  # REQ-1923
            if _m365_refusal is not None:
                return _m365_refusal
            # REQ-2113: a new address is downloaded again; the same one keeps the copy it made
            # (its TTL fetches it again), so a save that changes nothing else copies nothing.
            _fetch = input.download_from and input.download_from != existing.get("download_from")
            _logs_refusal = (
                (await download_source_file(input) if _fetch else None)
                or logs_refusal(input)
                or file_source_path(input)
                or jdbc_source_refusal(input)  # REQ-2191
                or spark_source_refusal(input)  # REQ-2272
                or excel_hints_refusal(input)
                or files_source_glob_refusal(input)  # REQ-788
            )  # REQ-1996/1997/2113/2096
            if _logs_refusal is not None:
                return _logs_refusal
            # As entered: a value, or a reference the operator typed.
            password_ref = input.password or ""
            _stored_mapping = _parse_mapping_json(input.mapping_json)
            _profiler_refusal = _refuse_invalid_profiler(  # REQ-1934
                input.id, input.type, _stored_mapping
            )
            if _profiler_refusal is not None:
                return _profiler_refusal
            _sparql_refusal = sparql_source_refusal(  # REQ-2138
                input.id, input.type, _stored_mapping, input.host, input.username, password_ref
            )
            if _sparql_refusal is not None:
                return _sparql_refusal
            from provisa.api.admin._code_source_registration import record_code
            from provisa.api.admin._connector_values import fixed_refusal, input_settings

            _fixed_refusal = await fixed_refusal(  # REQ-2221
                _conn, input.id, existing["mapping"], input_settings(input), _stored_mapping
            )
            if _fixed_refusal is not None:
                return _fixed_refusal
            _code_refusal = await record_code(  # REQ-1984, REQ-1993, REQ-2267
                # REQ-1919: the form keeps the stored address (KEPT_ON_FORM_EDIT).
                input.id,
                input.type,
                _stored_mapping,
                input.path,
                base_url=existing["base_url"],
                reached=_reached(input, password_ref),  # REQ-2486
            )
            if _code_refusal is not None:
                return _code_refusal
            _hints = _federation_hints_from_input(input)
            _kept = {name: existing[name] for name in source_repo.KEPT_ON_FORM_EDIT}
            if input.type == "neo4j":  # REQ-295: the address the form shows is the one it saves
                from provisa.neo4j.persist import edited_address

                _kept["base_url"], _hints = edited_address(existing, input.host, input.port, _hints)
            model = SourceModel(
                id=input.id,
                type=SourceTypeEnum(input.type),
                host=input.host,
                port=input.port,
                database=input.database,
                username=input.username,
                password=password_ref,
                path=input.path,
                description=input.description,
                mapping=_stored_mapping,
                federation_hints=_hints,
                change_signal=input.change_signal,
                load_protected=input.load_protected,  # REQ-1141
                off_peak_window=input.off_peak_window,  # REQ-1141
                off_peak_tz=input.off_peak_tz,  # REQ-1141
                cache_enabled=input.cache_enabled,
                cache_ttl=input.cache_ttl,
                replicate=input.replicate,  # REQ-826
                # REQ-1921: kept; a source's region changes only through setSourceRegion.
                region=existing["region"],
                max_live_concurrency=input.max_live_concurrency,  # REQ-1909
                sentinel_path=input.sentinel_path,  # REQ-1148
                download_from=input.download_from,  # REQ-2113
                freshness_gate=input.freshness_gate,  # REQ-860
                cdc=await stored_cdc(info, input),  # REQ-1951
                # REQ-1919: the settings the form does not carry are kept as the store holds them;
                # writing a default over one would change it without anyone choosing to.
                **_kept,
            )
            if carried(input.gql_naming_convention):
                model.gql_naming_convention = stored_convention(input.gql_naming_convention)
            if carried(input.approval_hook):
                model.approval_hook = input.approval_hook is True  # REQ-204
            if input.allowed_domains is not None:
                from provisa.api.admin.capabilities import require_reach_of_added_domains

                require_reach_of_added_domains(  # REQ-1531: see create_source
                    info,
                    existing["allowed_domains"] or [],
                    input.allowed_domains,
                    empty_is_all=True,
                )
            from provisa.core.secrets_store import bound_to_request_org

            async with bound_to_request_org():  # REQ-1695: the form's references resolve here
                _cp_refusal = _control_plane_source_refusal(input)  # REQ-2387
            if _cp_refusal is not None:
                return _cp_refusal

        async def _save() -> MutationResult:
            """Store the source, and have this worker and the engine follow it."""
            from provisa.core import config_stamp
            from provisa.quickbooks.settings import InvalidQuickBooksSource

            async with pool.acquire() as conn:
                try:
                    # One transaction: a source is never stored at one address with its tables
                    # still read, and its login sent, at another.
                    async with conn.transaction():
                        await source_repo.upsert(cast("Connection", conn), model)
                        if input.allowed_domains is not None:
                            await source_repo.update_values(
                                conn, input.id, {"allowed_domains": input.allowed_domains}
                            )
                        await follow_source_edit(cast("Connection", conn), model)
                except InvalidQuickBooksSource as invalid:  # REQ-2197: nothing was stored
                    return MutationResult(
                        success=False,
                        message=str(invalid),
                        code="quickbooks.source_invalid",
                        params={"source": input.id},
                    )
                _stored_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]

            from provisa.api.org_runtime import count_source_moves

            await count_source_moves(_app_state, pool)  # REQ-1914: before any connection follows
            if input.type == "quickbooks":
                from provisa.quickbooks.token import entered_on_save

                # REQ-2197: a refresh token the save changed replaces the one kept for the company.
                await entered_on_save(
                    input.id,
                    database=input.database,
                    before_mapping=existing["mapping"],
                    mapping=_stored_mapping,
                )

            await restart_source_server(model)
            if input.type == "sparql":  # REQ-2138: its live reads use the credential just saved
                refresh_sparql_api_source(
                    input.id, _stored_mapping, input.host, input.username, password_ref
                )

            from provisa.api.app import state
            from provisa.api.app_loaders import open_source_pool, takes_pool
            from provisa.core.repositories.source import source_from_row
            from provisa.core.secrets_store import bound_to_request_org

            # REQ-053, REQ-1882: the pool is reopened from the source as stored, by the call a
            # restart makes, so every connection field reaches it (PgBouncer, pool sizes, the
            # connection extras): an edit that passed its own arguments dialled PostgreSQL
            # directly for a PgBouncer source until its pool was next rebuilt.
            async with pool.acquire() as conn:
                _stored_row = await source_repo.get(cast("Connection", conn), input.id)
            assert _stored_row is not None, "the source was stored just above"
            stored = source_from_row(dict(_stored_row))
            if takes_pool(stored):
                await state.source_pools.remove(input.id)
                try:
                    # REQ-1695: the password the pool dials with is the persisted REFERENCE, resolved
                    # inside the org's vault -- the same value every other reader of this source gets.
                    async with bound_to_request_org():
                        await open_source_pool(state, stored, made_at=_stored_at)
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Direct pool for %r failed — the engine-routed queries still work.",
                        input.id,
                    )
            state.source_types[input.id] = input.type
            # REQ-1757: see create_source's identical fix above — was hardcoded "" regardless of type.
            # The model's own dialect, as there: a JDBC source's is its own (REQ-2191).
            state.source_dialects[input.id] = model.dialect or ""
            # As create_source publishes them: the settings a reader holding only the source's id
            # reads with its type (connector_pushdown, REQ-2191), as they now are.
            if model.federation_hints:
                state.source_federation_hints[input.id] = dict(model.federation_hints)
            else:
                state.source_federation_hints.pop(input.id, None)
            if input.allowed_domains is not None:
                state.source_allowed_domains[input.id] = list(input.allowed_domains)

            # Keep catalog name in sync with the (possibly renamed) source config.
            from provisa.api.app_loaders import catalog_name_for_source

            # Source id only — see the same derivation in create_source above for why `input.database`
            # (the remote database/tenant) is not a catalog name, the fixed-catalog exception, and the
            # adapter-fetched-under-Trino exception (REQ-1730).
            state.source_catalogs[input.id] = catalog_name_for_source(
                state, input.type, input.id, model.federation_hints
            )

            # REQ-1730: the source is provisioned again on the engine bound now -- the one it was saved
            # under, or another one swapped to since -- with the settings just saved.
            async with bound_to_request_org():
                await _synthesize_mapping_dsl_tables(pool, model)
                await _cache_prometheus_label_columns(pool, state, model)
                not_attached = _register_source_on_engine(state, model, input, _stored_at)
            # Its tables already registered compile against the catalog name just recorded, and a
            # table whose rows the engine lands gets its replica on this engine (a swap leaves none:
            # airport/firebird SCHEMA_NOT_FOUND on Trino, reproduced live).
            await _rebuild_schemas()
            try:
                await state.federation_engine.reconcile_landed_tables()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Landed-table reconcile failed after update_source", exc_info=True
                )

            # Invalidate and re-index catalog cache (REQ-464)
            from provisa.discovery.catalog_cache import (
                invalidate_source as _invalidate,
                index_source as _index_source,
                index_task_name,
            )

            async def _reindex():
                await _invalidate(state.tenant_db, input.id)
                await _index_source(
                    input.id,
                    pool,
                    state.federation_engine,
                    state.source_pools.now("the catalog index"),
                    state.source_types,
                    state,
                )

            # REQ-1882: background worker, not the request's own loop (which cancels leftover tasks
            # when the request ends).
            from provisa.core.connection_loop import spawn_background

            spawn_background(_reindex(), name=index_task_name("reindex", input.id))

            if input.type == "data_profiler":  # REQ-1934: a changed schedule reschedules
                from provisa.api.admin.schema_mutation_ops import reschedule_org_triggers

                await reschedule_org_triggers()
            if (
                input.type == "servicenow"
            ):  # REQ-1954: its APIs' source follows its address and credential
                from provisa.api.admin._servicenow_companion import sync_companion

                async with (await _get_pool()).acquire() as _companion_conn:
                    await sync_companion(cast("Connection", _companion_conn), input.id)
                await _rebuild_schemas()
            if not_attached is not None:  # REQ-1914: saved, and told it is not attached
                return not_attached
            async with bound_to_request_org():
                logs_said = await logs_notes(input)
            if logs_said is not None:  # REQ-2451: saved, and told what is wrong with a log
                return logs_said
            return MutationResult(
                success=True,
                message=f"Source {input.id!r} updated",
                code="schema.source_updated",
                params={"source": input.id},
            )

        return await saved_to_its_end(_save())

    @strawberry.mutation
    async def rename_source(self, info: StrawberryInfo, old_id: str, new_id: str) -> MutationResult:
        require_capability(info, "source_registration")
        from provisa.core.repositories import source as source_repo

        if not new_id.strip():
            return MutationResult(
                success=False, message="New ID must not be empty", code="schema.new_id_empty"
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            try:
                renamed = await source_repo.rename(cast("Connection", conn), old_id, new_id)
            except source_repo.SourceIdTaken as taken:
                return MutationResult(
                    success=False,
                    message=str(taken),
                    code="schema.source_id_taken",
                    params={"source": taken.source_id},
                )
        if renamed:
            return MutationResult(
                success=True,
                message=f"Source renamed {old_id!r} → {new_id!r}",
                code="schema.source_renamed",
                params={"old": old_id, "new": new_id},
            )
        return MutationResult(
            success=False,
            message=f"Source {old_id!r} not found",
            code="schema.source_not_found",
            params={"source": old_id},
        )

    @strawberry.mutation
    async def delete_source(self, info: StrawberryInfo, id: str) -> MutationResult:
        require_capability(info, "source_registration")
        from provisa.api.admin.read_rights import reader_for

        return await _delete_source(id, reader_for(info))

    @strawberry.mutation
    async def attach_log(
        self, info: StrawberryInfo, source_id: str, logs_source_id: str
    ) -> MutationResult:  # REQ-2451
        """The log ``logs_source_id`` reads becomes the log of the source it describes: its table
        with its rows and its read position. The Logs source, which then reads nothing, is
        deleted."""
        require_capability(info, "source_registration")
        from provisa.api.admin.read_rights import reader_for
        from provisa.api.app import state
        from provisa.api.org_runtime import count_source_moves
        from provisa.core.secrets_store import bound_to_request_org
        from provisa.logs.attach import AttachRefused, attach

        async def _attached() -> MutationResult:
            try:
                async with bound_to_request_org():
                    await attach(state, source_id, logs_source_id)
            except AttachRefused as refused:
                reason = client_text(str(refused))
                return MutationResult(
                    success=False,
                    message=reason,
                    code="schema.log_not_attached",
                    params={"source": source_id, "reason": reason},
                )
            await count_source_moves(state, await _get_pool())  # REQ-1914: its settings changed
            deleted = await _delete_source(logs_source_id, reader_for(info))  # it rebuilds
            if not deleted.success:
                return deleted
            return MutationResult(
                success=True,
                message=f"The log of {logs_source_id!r} is now held by source {source_id!r}",
                code="schema.log_attached",
                params={"source": source_id, "logs_source": logs_source_id},
            )

        return await saved_to_its_end(_attached())

    @strawberry.mutation
    async def create_domain(
        self, info: StrawberryInfo, input: DomainInput
    ) -> MutationResult:  # REQ-021, REQ-1531
        # REQ-1531: the domain vocabulary itself is the org_admin's. A member scoped to sales cannot
        # answer their own scoping by minting a domain, so this is gated by the right that owns the
        # org's domains and NOT by domain membership — there is no domain to be a member of yet.
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.metadata_export.refs import RESERVED_KIND_KEYWORDS

        require_capability(info, "org_settings")
        from provisa.core.models import Domain as DomainModel
        from provisa.core.repositories import domain as domain_repo

        # REQ-1385: kind keywords are reserved URI path segments; a domain with one of these
        # names would make its semantic URIs unparseable.
        #
        # REQ-1526: EVERY SEGMENT, not the whole id. A hierarchical id is split on "/" into path
        # segments both by the URI builder and by the serialized directory tree, so "a/tables" plants
        # a domain directory exactly where the kind directory goes even though the id as a whole
        # matches no reserved word. Checking the id entire only ever caught the one-segment case.
        # REQ-1592: "*" already means "every domain" on a role's domain_access and on a glossary
        # term's scope. A domain literally named "*" would collide with both readings — a term
        # scoped to it would read as enterprise-wide, and a role granted it as unlimited.
        from provisa.core.glossary import ENTERPRISE_DOMAIN

        if ENTERPRISE_DOMAIN in input.id.split("/"):
            return MutationResult(
                success=False,
                message=f"Domain id {input.id!r} uses the reserved word {ENTERPRISE_DOMAIN!r}",
                code="schema.domain_reserved_word",
                params={"domain": input.id, "reserved": ENTERPRISE_DOMAIN},
            )
        reserved = [seg for seg in input.id.split("/") if seg in RESERVED_KIND_KEYWORDS]
        if reserved:
            return MutationResult(
                success=False,
                message=f"Domain id {input.id!r} uses the reserved word {reserved[0]!r}",
                code="schema.domain_reserved_word",
                params={"domain": input.id, "reserved": reserved[0]},
            )
        pool = await _get_pool()
        model = DomainModel(
            id=input.id,
            description=input.description,
            graphql_alias=input.graphql_alias or None,
            parent_domain_id=input.parent_domain_id or None,  # REQ-1363
        )
        from provisa.security.domain_tree import parent_map, parent_problem

        async with pool.acquire() as conn:
            # A create makes a new domain: an existing id is refused by name, nothing written.
            if await domain_repo.get(cast("Connection", conn), input.id) is not None:
                return MutationResult(
                    success=False,
                    message=f"Domain {input.id!r} already exists",
                    code="schema.domain_id_taken",
                    params={"domain": input.id},
                )
            # REQ-1363: the parent is a domain that exists. Refused by name, before the write.
            held = parent_map(await domain_repo.list_all(cast("Connection", conn)))
            problem = parent_problem(input.id, model.parent_domain_id, held)
            if problem is not None:
                return MutationResult(
                    success=False,
                    message=problem,
                    code="schema.domain_parent_invalid",
                    params={"domain": input.id, "parent": model.parent_domain_id},
                )
            from provisa.entitlements.owners import (
                OwnerChangeRefused,
                OwnerRefused,
                OwnerRoleRefused,
                save_domain_stewards,
            )

            _conn = cast("Connection", conn)
            try:
                async with _conn.transaction():
                    await domain_repo.upsert(_conn, model)
                    # REQ-609, REQ-2219 (amended 2026-11-23): the Steward field names people and
                    # roles; saving writes their domain_steward rows naming the new domain.
                    changed = await save_domain_stewards(
                        _conn,
                        input.id,
                        input.stewards,
                        roles=input.steward_roles,
                        changer=_changer(info),
                        set_by=_writer_id(info),
                    )
            except LabelClash as clash:
                # REQ-572: a label never names both a domain and a table; both are named.
                return label_clash_result(clash)
            except (OwnerRefused, OwnerRoleRefused, OwnerChangeRefused) as refused:
                return _owner_refusal(refused, "domain", input.id)
            if changed:
                await _reload_owner_rows(_conn, changed)
        if model.parent_domain_id is not None:
            # REQ-1363: a role that lists the parent reaches the new domain now -- a member scoped
            # to the business unit registers into its new organization without a role edit.
            await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"Domain {input.id!r} created",
            code="schema.domain_created",
            params={"domain": input.id},
        )

    @strawberry.mutation
    async def set_domain_stewards(
        self,
        info: StrawberryInfo,
        domain_id: str,
        stewards: list[str],
        steward_roles: list[str] | None = None,
    ) -> MutationResult:  # REQ-609, REQ-2219
        """A domain's Steward field saved: ``stewards`` (people, by user id) become the people
        whose domain_steward rows name it, and the rows of anyone else naming it end;
        ``steward_roles``, when given, the roles (every holder of each a steward). Only an org
        admin (org_settings) or a current steward of the domain changes it (REQ-2219, amended
        2026-11-23). A person or role not holding domain_steward is refused by name and nothing is
        written."""
        from provisa.core.repositories import domain as domain_repo
        from provisa.entitlements.owners import (
            OwnerChangeRefused,
            OwnerRefused,
            OwnerRoleRefused,
            save_domain_stewards,
        )

        pool = await _get_pool()
        async with pool.acquire() as conn:
            _conn = cast("Connection", conn)
            if await domain_repo.get(_conn, domain_id) is None:
                return MutationResult(
                    success=False,
                    message=f"Domain {domain_id!r} not found",
                    code="schema.domain_not_found",
                    params={"domain": domain_id},
                )
            try:
                async with _conn.transaction():
                    changed = await save_domain_stewards(
                        _conn,
                        domain_id,
                        stewards,
                        roles=steward_roles,
                        changer=_changer(info),
                        set_by=_writer_id(info),
                    )
            except (OwnerRefused, OwnerRoleRefused, OwnerChangeRefused) as refused:
                return _owner_refusal(refused, "domain", domain_id)
            if changed:
                await _reload_owner_rows(_conn, changed)
        return MutationResult(
            success=True,
            message=f"Domain {domain_id!r} stewards saved",
            code="schema.domain_stewards_saved",
            params={"domain": domain_id},
        )

    @strawberry.mutation
    async def delete_domain(self, info: StrawberryInfo, id: str) -> MutationResult:  # REQ-1531
        from provisa.api.admin.capabilities import require_capability
        from provisa.core.repositories import domain as domain_repo

        require_capability(info, "org_settings")  # REQ-1531: see create_domain

        pool = await _get_pool()
        async with pool.acquire() as conn:
            try:
                deleted = await domain_repo.delete(cast("Connection", conn), id)
            except domain_repo.DomainDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(cast("Connection", conn), reader_for(info), refused)
                # REQ-1917: a domain is deleted only when nothing refers to it; every
                # dependent is named and nothing is removed.
                return MutationResult(
                    success=False,
                    message=_said,
                    code=(
                        "schema.domain_has_dependents"
                        if refused.reason == "dependents"
                        else "schema.domain_is_system"
                    ),
                    params={
                        "domain": id,
                        "dependents": _named,
                    },
                )
        if deleted:
            # The domain's catalog entry and alias must not outlive it in the built schemas.
            await _rebuild_schemas()
            return MutationResult(
                success=True,
                message=f"Domain {id!r} deleted",
                code="schema.domain_deleted",
                params={"domain": id},
            )
        return MutationResult(
            success=False,
            message=f"Domain {id!r} not found",
            code="schema.domain_not_found",
            params={"domain": id},
        )

    @strawberry.mutation
    async def create_data_product(
        self, info: StrawberryInfo, input: DataProductInput
    ) -> MutationResult:  # REQ-1634
        return await _save_data_product(info, input, creating=True)

    @strawberry.mutation
    async def update_data_product(
        self, info: StrawberryInfo, input: DataProductInput
    ) -> MutationResult:  # REQ-1634
        return await _save_data_product(info, input, creating=False)

    @strawberry.mutation
    async def set_data_product_members(
        self,
        info: StrawberryInfo,
        id: str,
        table_ids: list[int],
        command_names: list[str],
    ) -> MutationResult:  # REQ-1634
        """The product's members become exactly these tables and commands."""
        return await _set_data_product_members(info, id, table_ids, command_names)

    @strawberry.mutation
    async def delete_data_product(
        self, info: StrawberryInfo, id: str
    ) -> MutationResult:  # REQ-1634
        from provisa.api.admin.capabilities import require_capability
        from provisa.core.repositories import data_product as data_product_repo

        from provisa.api.admin.capabilities import require_right_in_domains

        require_capability(info, "data_product_rw")  # REQ-1634: see create_data_product

        pool = await _get_pool()
        async with pool.acquire() as conn:
            stored = await data_product_repo.get(cast("Connection", conn), id)
            if stored is not None:  # REQ-1944: an absent product is the not-found below
                require_right_in_domains(info, "data_product_rw", {stored["domain_id"]})
            try:
                from provisa.entitlements.owners import end_product_owners

                ended: set[str] = set()
                async with cast("Connection", conn).transaction():
                    if stored is not None:
                        # REQ-2219: no row is left naming a product that is gone.
                        ended = await end_product_owners(
                            cast("Connection", conn), id, stored["domain_id"], set_by=None
                        )
                    deleted = await data_product_repo.delete(cast("Connection", conn), id)
            except data_product_repo.DataProductDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(cast("Connection", conn), reader_for(info), refused)
                # REQ-1918: a data product is blocked by its members; each is named.
                return MutationResult(
                    success=False,
                    message=_said,
                    code="schema.data_product_has_dependents",
                    params={
                        "data_product": id,
                        "dependents": _named,
                    },
                )
            if deleted and ended:
                from provisa.api.app import state
                from provisa.entitlements.owners import reload_owner_rows

                await reload_owner_rows(cast("Connection", conn), state, ended)
        if deleted:
            return MutationResult(
                success=True,
                message=f"Data product {id!r} deleted",
                code="schema.data_product_deleted",
                params={"data_product": id},
            )
        return MutationResult(
            success=False,
            message=f"Data product {id!r} not found",
            code="schema.data_product_not_found",
            params={"data_product": id},
        )

    # REQ-1634 STATUS: a data product's lifecycle, one mutation per action.

    @strawberry.mutation
    async def publish_data_product(self, info: StrawberryInfo, id: str) -> MutationResult:
        from provisa.core.repositories import data_product as data_product_repo

        return await _change_product_status(
            info, id, "published", lambda conn, by: data_product_repo.publish(conn, id, by=by)
        )

    @strawberry.mutation
    async def deprecate_data_product(
        self, info: StrawberryInfo, id: str, reason: str, retire_on: date | None = None
    ) -> MutationResult:
        from provisa.core.repositories import data_product as data_product_repo

        return await _change_product_status(
            info,
            id,
            "deprecated",
            lambda conn, by: data_product_repo.deprecate(
                conn, id, reason=reason, retire_on=retire_on, by=by, today=date.today()
            ),
        )

    @strawberry.mutation
    async def retire_data_product(
        self, info: StrawberryInfo, id: str, reason: str, successor: str | None = None
    ) -> MutationResult:
        from provisa.core.repositories import data_product as data_product_repo

        return await _change_product_status(
            info,
            id,
            "retired",
            lambda conn, by: data_product_repo.retire(
                conn, id, reason=reason, successor=successor, by=by
            ),
        )

    @strawberry.mutation
    async def restore_data_product(self, info: StrawberryInfo, id: str) -> MutationResult:
        from provisa.core.repositories import data_product as data_product_repo

        return await _change_product_status(
            info, id, "restored", lambda conn, by: data_product_repo.restore(conn, id, by=by)
        )

    @strawberry.mutation
    async def restore_model_object(
        self, info: StrawberryInfo, kind: str, key: str
    ) -> MutationResult:  # REQ-2248
        """Restore a retired source, domain, table, column, relationship, tag or metric
        (``kind``) named by ``key`` as the retired listing names it: the same object, served
        again; a source or domain at the id it had, with its tables."""
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _conn = cast("Connection", conn)
            try:
                async with _conn.transaction():
                    compiled = await MetricCheck.begin(_conn)  # REQ-2438
                    # The gate is the kind's delete right, in its domains (restore_retired).
                    result = await restore_retired(info, _conn, kind, key)
                    await compiled.require(_conn, saved={key} if kind == "metric" else ())
            except MetricNotCompiled as refused:
                return await metric_refusal(
                    info, _conn, refused, saved={key} if kind == "metric" else ()
                )
        if result.success:
            if kind == "tag":
                await _refresh_config_tags()
            await _rebuild_schemas()
        return result

    @strawberry.mutation
    async def create_tag(
        self,
        info: StrawberryInfo,
        input: TagInput,
        citations: list[LibraryCitationInput] | None = None,
    ) -> MutationResult:  # REQ-1373, REQ-1375, REQ-1944, REQ-2208
        """``citations``, when given, is the tag's whole set of definition citations."""
        return await _save_tag(info, input, creating=True, cited=citations)

    @strawberry.mutation
    async def update_tag(
        self,
        info: StrawberryInfo,
        input: TagInput,
        citations: list[LibraryCitationInput] | None = None,
    ) -> MutationResult:  # REQ-1373, REQ-1375, REQ-1944, REQ-2208
        """``citations``, when given, is the tag's whole set of definition citations."""
        return await _save_tag(info, input, creating=False, cited=citations)

    @strawberry.mutation
    async def delete_tag(
        self, info: StrawberryInfo, id: str
    ) -> MutationResult:  # REQ-1373, REQ-1375, REQ-1944
        _require_tag_editor(info)
        from provisa.core.models import DERIVED_TAG_IDS, SYSTEM_TAG_IDS, base_tag_id
        from provisa.core.repositories import tag as tag_repo

        # REQ-1467: on the base id, so "entity:customer" is refused as the system tag it names
        # rather than looked up as a user tag, found missing, and reported as not found.
        if base_tag_id(id) in SYSTEM_TAG_IDS + DERIVED_TAG_IDS:
            return MutationResult(
                success=False,
                message=f"Tag {id!r} is a system tag and cannot be deleted",
                code="schema.tag_system_immutable",
                params={"tag": id},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            existing = await tag_repo.get(cast("Connection", conn), id)
            if existing is not None and existing["sensitive"]:
                # REQ-1943: deleting a sensitive tag removes it from every column carrying it,
                # in every domain (REQ-1944).
                require_right_in_domains(info, SENSITIVE_DATA, {ALL_DOMAINS})
            else:
                require_capability(info, "table_registration")
            try:
                deleted = await tag_repo.delete(cast("Connection", conn), id)
            except tag_repo.TagDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(cast("Connection", conn), reader_for(info), refused)
                # REQ-1384: a tag that carries a row filter is not deleted; the filter is named
                # and nothing is removed.
                return MutationResult(
                    success=False,
                    message=_said,
                    code="schema.tag_has_dependents",
                    params={
                        "tag": id,
                        "dependents": _named,
                    },
                )
        if not deleted:
            return MutationResult(
                success=False,
                message=f"Tag {id!r} not found",
                code="schema.tag_not_found",
                params={"tag": id},
            )
        await _refresh_config_tags()
        return MutationResult(
            success=True,
            message=f"Tag {id!r} deleted",
            code="schema.tag_deleted",
            params={"tag": id},
        )

    @strawberry.mutation
    async def assign_tag(
        self,
        info: StrawberryInfo,
        input: TagAssignmentInput,
        citations: list[LibraryCitationInput] | None = None,
    ) -> MutationResult:  # REQ-1376/1377, REQ-1944, REQ-2208
        """Put the tag on the object, or change that assignment. ``citations``, when given, is the
        whole set the assignment cites, written with it in one transaction: all of it or none."""
        _require_tag_editor(info, input.object_type)
        from provisa.core.models import TagAssignment as TagAssignmentModel
        from provisa.core.repositories import tag as tag_repo

        model = TagAssignmentModel(
            tag_id=input.tag_id,
            object_type=input.object_type,
            source_id=input.source_id,
            table_id=input.table_id,
            column_name=input.column_name,
            relationship_id=input.relationship_id,
            command_name=input.command_name,
            term_id=input.term_id,  # REQ-2145
            product_id=input.product_id,  # REQ-1634
            document_id=input.document_id,  # REQ-2208
            section_heading=input.section_heading,
            section_page=input.section_page,
            rls_rule_id=input.rls_rule_id,  # REQ-2208
            role_id=input.role_id,
            metric_name=input.metric_name,
            agent_name=input.agent_name,  # REQ-2465
            domain_id=input.domain_id,  # REQ-1375 (amended 2026-12-08)
            reason=(input.reason or "").strip() or None,
            expires_on=(input.expires_on or "").strip() or None,
            why=input.why,  # REQ-2094
        )
        problem = _assignment_target_problem(model)
        if problem is not None:
            return problem
        if model.expires_on is not None:
            import datetime as _dt

            try:
                _dt.date.fromisoformat(model.expires_on)
            except ValueError:
                return MutationResult(
                    success=False,
                    message=f"expires_on must be an ISO date, got {model.expires_on!r}",
                    code="schema.tag_bad_expires_on",
                    params={"expiresOn": model.expires_on},
                )
        if input.also_term and model.object_type != "column":
            return MutationResult(
                success=False,
                message="alsoTerm puts a column's tag on the column's term; it takes a column",
                code="tag.also_term_needs_column",
                params={"tag": input.tag_id, "objectType": model.object_type},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            refused = await _require_tag_target_domains(info, cast("Connection", conn), model)
            if refused is not None:
                return refused
            tag_row = await tag_repo.get(cast("Connection", conn), input.tag_id)
            if tag_row is None:
                return MutationResult(
                    success=False,
                    message=f"Tag {input.tag_id!r} not found",
                    code="schema.tag_not_found",
                    params={"tag": input.tag_id},
                )
            if input.also_term:  # REQ-2145
                model, refused = await _on_columns_term(cast("Connection", conn), model)
                if refused is not None:
                    return refused
            # REQ-2208 (A TAG IS OFFERED BY DOMAIN): on objects of the tag's domains only.
            refused = await _tag_domain_refusal(info, cast("Connection", conn), tag_row, model)
            if refused is not None:
                return refused
            if model.object_type == "term":  # REQ-2145
                assert model.term_id is not None
                await _require_term_tagger(info, cast("Connection", conn), model.term_id)
                refused = await _term_tag_refused(cast("Connection", conn), model)
                if refused is not None:
                    return refused
            if model.object_type == "table" and model.table_id is not None:  # REQ-1384
                misfit = await _tag_filter_problem(
                    cast("Connection", conn), model.tag_id, model.table_id
                )
                if misfit is not None:
                    return MutationResult(
                        success=False,
                        message=f"Tag {input.tag_id!r} cannot go on this table: {misfit}",
                        code="schema.tag_filter_misfit",
                        params={"tag": input.tag_id, "reason": misfit},
                    )
            await _require_tag_assignment_right(
                info,
                cast("Connection", conn),
                tag_row,
                model.object_type,
                model.table_id,
                model.term_id,
                model.product_id,
                await _rule_domains_of(cast("Connection", conn), model),
                model,
            )
            for citation in citations or []:  # REQ-2208: a document the caller reads
                refused = await _unread_document(
                    info, cast("Connection", conn), citation.document_id
                )
                if refused is not None:
                    return refused
            refused = await _store_with_citations(
                info, cast("Connection", conn), model, tag_row, citations
            )
            if refused is not None:
                return refused
            covers = await _covers(cast("Connection", conn), model)  # REQ-2145
        await _refresh_config_tags()
        await _rebuild_if_tag_governs(model.tag_id, model.object_type)
        await _embedding_follows_tag(model, assigned=True)  # REQ-2282
        return MutationResult(
            success=True,
            message=f"Tag {input.tag_id!r} assigned",
            code="schema.tag_assigned",
            params={"tag": input.tag_id, "objectKey": model.object_key(), "covers": covers},
        )

    @strawberry.mutation
    async def unassign_tag(
        self, info: StrawberryInfo, input: TagAssignmentInput
    ) -> MutationResult:  # REQ-1377, REQ-1944
        _require_tag_editor(info, input.object_type)
        from provisa.core.models import TagAssignment as TagAssignmentModel
        from provisa.core.repositories import tag as tag_repo

        model = TagAssignmentModel(
            tag_id=input.tag_id,
            object_type=input.object_type,
            source_id=input.source_id,
            table_id=input.table_id,
            column_name=input.column_name,
            relationship_id=input.relationship_id,
            command_name=input.command_name,
            term_id=input.term_id,  # REQ-2145
            product_id=input.product_id,  # REQ-1634
            document_id=input.document_id,  # REQ-2208
            section_heading=input.section_heading,
            section_page=input.section_page,
            rls_rule_id=input.rls_rule_id,  # REQ-2208
            role_id=input.role_id,
            metric_name=input.metric_name,
            agent_name=input.agent_name,  # REQ-2465
            domain_id=input.domain_id,  # REQ-1375 (amended 2026-12-08)
        )
        problem = _assignment_target_problem(model)
        if problem is not None:
            return problem
        pool = await _get_pool()
        async with pool.acquire() as conn:
            refused = await _require_tag_target_domains(info, cast("Connection", conn), model)
            if refused is not None:
                return refused
            tag_row = await tag_repo.get(cast("Connection", conn), input.tag_id)
            if model.object_type == "term":  # REQ-2145
                assert model.term_id is not None
                await _require_term_tagger(info, cast("Connection", conn), model.term_id)
            if tag_row is None:
                require_capability(info, tag_right(model.object_type))
            else:
                # REQ-1943: removing a sensitive tag from a column stops it being sensitive.
                await _require_tag_assignment_right(
                    info,
                    cast("Connection", conn),
                    tag_row,
                    input.object_type,
                    input.table_id,
                    input.term_id,
                    input.product_id,
                    await _rule_domains_of(cast("Connection", conn), model),
                    model,
                )
            if model.object_type == "column":  # REQ-2145
                from provisa.core.term_tags import inherited_from

                assert model.table_id is not None and model.column_name is not None
                through = await inherited_from(
                    cast("Connection", conn),
                    model.table_id,
                    model.column_name,
                    model.base_tag_id(),
                )
                if through is not None:
                    return MutationResult(
                        success=False,
                        message=(
                            f"This column is PII because it means {through['term']}. Unmark "
                            "that meaning, or move the column if it means something else."
                        ),
                        code="tag.inherited_from_term",
                        params={
                            "tag": input.tag_id,
                            "column": model.column_name,
                            "term": through["term"],
                        },
                    )
            try:
                removed = await tag_repo.unassign(
                    cast("Connection", conn), input.tag_id, model.object_key(), model.object_type
                )
            except tag_repo.TechnicalBuiltIn as exc:  # REQ-1375 (amended 2026-12-08)
                return MutationResult(
                    success=False, message=str(exc), code=exc.code, params=exc.params
                )
        if not removed:
            return MutationResult(
                success=False,
                message=f"Tag {input.tag_id!r} is not assigned to that object",
                code="schema.tag_assignment_not_found",
                params={"tag": input.tag_id, "objectKey": model.object_key()},
            )
        await _refresh_config_tags()
        await _rebuild_if_tag_governs(model.tag_id, model.object_type)
        await _embedding_follows_tag(model, assigned=False)  # REQ-2282
        return MutationResult(
            success=True,
            message=f"Tag {input.tag_id!r} unassigned",
            code="schema.tag_unassigned",
            params={"tag": input.tag_id, "objectKey": model.object_key()},
        )

    @strawberry.mutation
    async def cite_tag_definition(
        self, info: StrawberryInfo, tag_id: str, citation: LibraryCitationInput
    ) -> MutationResult:  # REQ-2208
        """The tag's definition cites a library document or section (the one that defines it);
        citing it again records the section's text as it is now, confirming a flagged one."""
        return await _change_citation(info, tag_id, None, citation, adding=True)

    @strawberry.mutation
    async def uncite_tag_definition(
        self, info: StrawberryInfo, tag_id: str, citation: LibraryCitationInput
    ) -> MutationResult:  # REQ-2208
        return await _change_citation(info, tag_id, None, citation, adding=False)

    @strawberry.mutation
    async def cite_tag_assignment(
        self, info: StrawberryInfo, assignment: TagAssignmentInput, citation: LibraryCitationInput
    ) -> MutationResult:  # REQ-2208
        """One assignment of a tag cites a library document or section that traces or confirms
        it; citing it again records the section's text as it is now."""
        return await _change_citation(info, assignment.tag_id, assignment, citation, adding=True)

    @strawberry.mutation
    async def uncite_tag_assignment(
        self, info: StrawberryInfo, assignment: TagAssignmentInput, citation: LibraryCitationInput
    ) -> MutationResult:  # REQ-2208
        return await _change_citation(info, assignment.tag_id, assignment, citation, adding=False)

    @strawberry.mutation
    async def upsert_tag_param_value(
        self, info: StrawberryInfo, input: TagParamValueInput
    ) -> MutationResult:  # REQ-1467
        """Add or re-describe a permitted parameter value for a parameterized tag.

        The value list is data, not definition — it is editable on a system tag, whose definition
        is not. An org that trades in vessels adds ``entity:vessel`` here; nothing in code has to
        know the word.
        """
        require_capability(info, "table_registration")
        from provisa.core.models import TAG_PARAM_SEPARATOR, TagParamValue
        from provisa.core.repositories import tag as tag_repo

        value = input.value.strip()
        if not value or TAG_PARAM_SEPARATOR in value:
            return MutationResult(
                success=False,
                message=(
                    f"Parameter value {input.value!r} must be non-empty and may not contain "
                    f"{TAG_PARAM_SEPARATOR!r}"
                ),
                code="schema.tag_param_value_invalid",
                params={"tag": input.tag_id, "value": input.value},
            )
        # REQ-1415: the value rides in the catalog description suffix with the tag id.
        from provisa.core.modeling_tags import TAG_SLUG_CHARSET, is_tag_slug

        if not is_tag_slug(value):
            return MutationResult(
                success=False,
                message=f"Parameter value {input.value!r} may only contain {TAG_SLUG_CHARSET}",
                code="schema.tag_param_value_not_slug",
                params={"tag": input.tag_id, "value": input.value},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            tag_row = await tag_repo.get(cast("Connection", conn), input.tag_id)
            if tag_row is None:
                return MutationResult(
                    success=False,
                    message=f"Tag {input.tag_id!r} not found",
                    code="schema.tag_not_found",
                    params={"tag": input.tag_id},
                )
            if tag_row["param_policy"] == "none":
                return MutationResult(
                    success=False,
                    message=f"Tag {input.tag_id!r} does not take values",
                    code="schema.tag_param_not_allowed",
                    params={"tag": input.tag_id, "value": value},
                )
            await tag_repo.upsert_param_value(
                cast("Connection", conn),
                TagParamValue(
                    tag_id=input.tag_id, value=value, description=input.description.strip()
                ),
            )
        return MutationResult(
            success=True,
            message=f"Value {value!r} saved for tag {input.tag_id!r}",
            code="schema.tag_param_value_saved",
            params={"tag": input.tag_id, "value": value},
        )

    @strawberry.mutation
    async def delete_tag_param_value(
        self, info: StrawberryInfo, tag_id: str, value: str
    ) -> MutationResult:  # REQ-1467
        """Remove a permitted value, refusing while any assignment still carries it.

        Deleting a value in use would leave those assignments naming a type the list no longer
        admits — legal in the database, unreachable from the picker, and silently unfixable.
        """
        require_capability(info, "table_registration")
        from provisa.core.repositories import tag as tag_repo

        pool = await _get_pool()
        async with pool.acquire() as conn:
            in_use = await tag_repo.param_value_assignment_count(
                cast("Connection", conn), tag_id, value
            )
            if in_use:
                return MutationResult(
                    success=False,
                    message=(
                        f"Value {value!r} is carried by {in_use} assignment(s) — "
                        "unassign them first"
                    ),
                    code="schema.tag_param_value_in_use",
                    params={"tag": tag_id, "value": value, "count": str(in_use)},
                )
            deleted = await tag_repo.delete_param_value(cast("Connection", conn), tag_id, value)
        if not deleted:
            return MutationResult(
                success=False,
                message=f"Tag {tag_id!r} has no value {value!r}",
                code="schema.tag_param_value_not_found",
                params={"tag": tag_id, "value": value},
            )
        return MutationResult(
            success=True,
            message=f"Value {value!r} removed from tag {tag_id!r}",
            code="schema.tag_param_value_deleted",
            params={"tag": tag_id, "value": value},
        )

    @strawberry.mutation
    async def create_role(
        self, info: StrawberryInfo, input: RoleInput
    ) -> MutationResult:  # REQ-042, REQ-059, REQ-060, REQ-215, REQ-1531
        return await _save_role(info, input, creating=True)

    @strawberry.mutation
    async def update_role(
        self, info: StrawberryInfo, input: RoleInput
    ) -> MutationResult:  # REQ-042, REQ-059, REQ-060, REQ-215, REQ-1531
        return await _save_role(info, input, creating=False)

    @strawberry.mutation
    async def register_table(
        self, info: StrawberryInfo, input: TableInput
    ) -> MutationResult:  # REQ-013, REQ-016, REQ-252, REQ-366, REQ-413, REQ-432, REQ-433, REQ-434
        """Register a source's table, or create a view (viewSql), with any computed columns
        (computedColumns)."""
        # REQ-1531: a registration naming no domain is refused by name, before its right is asked.
        _no_domain = table_domain_refusal(
            input.domain_id, input.table_name, input.alias, input.columns
        )
        if _no_domain is not None:
            return _no_domain
        from provisa.api.admin.materialize_right import MAY_ASK_FOR_A_VIEW, is_view

        # REQ-1327 (amended 2026-11-14 item 1): a view asks the right to author views, which
        # registering it asks (_ops.register_table), and never table registration; a caller who
        # may not even request one is refused here.
        if is_view(input):
            require_right_in_domains(info, MAY_ASK_FOR_A_VIEW, ())
        else:
            require_capability(info, "table_registration", domain_id=input.domain_id)
        from provisa.api.admin import _function_table as ft
        from provisa.api.admin._left_out import null_setting, register_left_out
        from provisa.api.admin._table_settings import null_refused

        _null = null_setting(input)
        if _null is not None:
            return null_refused(_null)
        register_left_out(input)
        from provisa.api.app import state as _state

        # REQ-1986 (ONE FIELD): an operation's table that requires a parameter is registered as
        # the operation's read, under the table's name; the table is the one derived from it.
        operation = await ft.parameterized_operation(
            _state, input.source_id, input.schema_name, input.table_name
        )
        if operation is not None and not is_view(input):
            return await ft.register_with_function(info, input, operation)
        return await _ops.register_table(info, input)

    @strawberry.mutation
    async def register_tables(
        self, info: StrawberryInfo, inputs: list[TableInput]
    ) -> list[TableRegistrationOutcome]:  # REQ-2234
        """Several tables registered in one action, each by registerTable."""
        from provisa.api.admin._batch_registration import register_tables

        from provisa.api.admin.materialize_right import MAY_ASK_FOR_A_VIEW, is_view

        # The right registerTable needs, asked once before any table is attempted; each table's
        # domain is then checked by registerTable itself, as is the right to author a view.
        if all(is_view(table) for table in inputs):
            require_right_in_domains(info, MAY_ASK_FOR_A_VIEW, ())
        else:
            require_capability(info, "table_registration")
        return await register_tables(info, inputs)

    @strawberry.mutation
    async def register_entity(self, info: StrawberryInfo, input: "EntityInput") -> MutationResult:
        """REQ-1164: entity sugar → lower to a (bitemporal, when historized) MV and register it.
        It is a view, so its registration asks what a view's does (REQ-1327, REQ-2516)."""
        from provisa.api.admin.materialize_right import MAY_ASK_FOR_A_VIEW
        from provisa.api.admin.modeling_register import entity_table_input

        require_right_in_domains(info, MAY_ASK_FOR_A_VIEW, ())
        return await _ops.register_table(info, entity_table_input(input))

    @strawberry.mutation
    async def register_fact(self, info: StrawberryInfo, input: "FactInput") -> MutationResult:
        """REQ-1164: fact sugar → lower to an aggregate MV + dimension relationships and register."""
        from provisa.api.admin.materialize_right import MAY_ASK_FOR_A_VIEW

        require_right_in_domains(info, MAY_ASK_FOR_A_VIEW, ())
        return await _single()._register_fact(info, input)

    async def _register_fact(
        self, info: StrawberryInfo, input: "FactInput", *, approved: bool = False
    ) -> MutationResult:
        """:meth:`register_fact`; ``approved``: a request to make it, carried out (REQ-2516)."""
        from provisa.api.admin import materialize_right
        from provisa.api.admin.modeling_register import fact_table_input

        from provisa.core.repositories import metric as metric_repo

        ti, rels, fact_metrics = fact_table_input(input)
        res = await _ops.register_table(
            info, ti, approved=approved, notes=materialize_right.form(materialize_right.FACT, input)
        )
        if not res.success or res.code == REQUEST_QUEUED:
            return res  # REQ-2516: queued, the fact is not there to link or measure yet
        # Relationships resolve tables by their VIRTUAL name (alias when set, else
        # table_name — find_by_table_name). Registration may auto-alias under the org
        # naming convention (dim_pet → dimPet), so resolve each side before linking.
        pool = await _get_pool()

        async def _virtual_name(name: str) -> str:
            async with pool.acquire() as conn:
                row = (
                    await conn.execute_core(
                        select(registered_tables.c.alias).where(
                            registered_tables.c.table_name == name
                        )
                    )
                ).fetchone()
            if row is None:
                raise ValueError(f"table {name!r} is not registered")
            return row.alias or name

        async with relationships_built_once():  # REQ-1914: its links build once
            for rel in rels:
                rel.source_table_id = await _virtual_name(rel.source_table_id)
                rel.target_table_id = await _virtual_name(rel.target_table_id)
                rr = await _save_relationship_as_caller(info, rel, creating=True)
                if not rr.success:
                    return rr
        # REQ-1320: each fact measure auto-registers as a governed metric (upsert by name).
        async with pool.acquire() as conn:
            _conn = cast("Connection", conn)
            _named = {m.name for m in fact_metrics}
            try:
                async with _conn.transaction():
                    compiled = await MetricCheck.begin(_conn)  # REQ-2438
                    for m in fact_metrics:
                        await metric_repo.upsert_of_fact(_conn, m)
                    await compiled.require(_conn, saved=_named)
            except MetricNotCompiled as refused:
                return await metric_refusal(info, _conn, refused, saved=_named)
        if fact_metrics:
            await _rebuild_schemas()  # republish state.metrics + schema metric blocks
        return MutationResult(
            success=True,
            message=(
                f"Fact {input.name!r} registered with {len(rels)} dimension link(s) "
                f"and {len(fact_metrics)} metric(s)"
            ),
            code="schema.fact_registered",
            params={"fact": input.name, "links": len(rels), "metrics": len(fact_metrics)},
        )

    @strawberry.mutation
    async def create_metric(
        self, info: StrawberryInfo, input: MetricInput
    ) -> MutationResult:  # REQ-1317
        return await _save_metric(info, input, creating=True)

    @strawberry.mutation
    async def update_metric(
        self, info: StrawberryInfo, input: MetricInput
    ) -> MutationResult:  # REQ-1317
        return await _save_metric(info, input, creating=False)

    @strawberry.mutation
    async def delete_metric(self, info: StrawberryInfo, name: str) -> MutationResult:  # REQ-1317
        """Delete a governed metric definition by name (REQ-1317)."""
        from provisa.api.admin.capabilities import require_capability
        from provisa.core.repositories import metric as metric_repo

        # REQ-1327 (amended 2026-11-14, item 2): authoring a metric asks create_view.
        require_capability(info, "create_view")
        from provisa.api.admin.domain_guard import metric_domains, require_domains
        from provisa.entitlements.owners import MetricEditRefused, require_may_edit_metric

        changer = _changer(info)
        pool = await _get_pool()
        async with pool.acquire() as conn:
            # REQ-1531: a metric is an object of every domain its expression reads from.
            domains = await metric_domains(cast("Connection", conn), name)
            if domains is not None:
                # REQ-2342: an org admin retires any metric; anyone else needs the edit right in
                # every domain it reads and to be one of its owners.
                if not changer.org_admin:
                    require_domains(info, domains)
                try:
                    await require_may_edit_metric(cast("Connection", conn), name, changer)
                except MetricEditRefused as refused:
                    return _metric_edit_refusal(refused)
            try:
                async with cast("Connection", conn).transaction():
                    compiled = await MetricCheck.begin(cast("Connection", conn))
                    deleted = await metric_repo.delete(cast("Connection", conn), name)
                    # REQ-2438: another metric composed of it (``metric('name')``) would not compile.
                    await compiled.require(cast("Connection", conn))
            except MetricNotCompiled as refused:
                return await metric_refusal(info, cast("Connection", conn), refused)
            except metric_repo.MetricDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(cast("Connection", conn), reader_for(info), refused)
                # REQ-1918: a view uses it; nothing is removed, each is named.
                return MutationResult(
                    success=False,
                    message=_said,
                    code="schema.metric_has_dependents",
                    params={
                        "metric": name,
                        "dependents": _named,
                    },
                )
        if deleted:
            await _rebuild_schemas()  # republish state.metrics + schema metric blocks
            return MutationResult(
                success=True,
                message=f"Metric {name!r} deleted",
                code="schema.metric_deleted",
                params={"metric": name},
            )
        return MutationResult(
            success=False,
            message=f"Metric {name!r} not found",
            code="schema.metric_not_found",
            params={"metric": name},
        )

    @strawberry.mutation
    async def update_table(
        self, info: StrawberryInfo, input: TableInput
    ) -> MutationResult:  # REQ-016, REQ-020, REQ-155, REQ-156
        """Update an existing table or view: its alias, description, column metadata, computed
        columns (computedColumns: add, change or remove one) and a view's SQL (viewSql). A setting
        left out is kept as stored; null, or an empty list, clears it."""
        from provisa.api.admin._hiding_guard import MAY_SAVE_A_TABLE

        # REQ-1531: a table stays in a domain; a save naming none is refused by name.
        _no_domain = table_domain_refusal(
            input.domain_id, input.table_name, input.alias, input.columns
        )
        if _no_domain is not None:
            return _no_domain
        # A caller holding no right any part of a save asks; which one it does ask is
        # require_table_save's question.
        require_right_in_domains(info, MAY_SAVE_A_TABLE, ())
        return await _single()._update_table(info, input)

    async def _update_table(
        self,
        info: StrawberryInfo,
        input: TableInput,
        *,
        requested: dict | None = None,
        notes: dict | None = None,
    ) -> MutationResult:
        """:meth:`update_table`. ``requested``: the payload of a request to materialize a view that
        a holder of the right has approved (REQ-2516), carried out on the approval's authority: its
        author's own rights to the edit were judged when it was raised, and the version it was
        raised at still has to be the stored one. ``notes``: what such a request keeps beside the
        save (the form it is made through)."""
        from provisa.api.admin._hiding_guard import (
            governance_sets,
            refuse_governance_sets,
            require_table_save,
        )

        _tagged = next((c.name for c in input.columns if c.supplied_tags is not None), None)
        if _tagged is not None:  # REQ-1923 (amended 2026-12-12)
            return MutationResult(
                success=False,
                message=(
                    f"Column {_tagged!r}: suppliedTags is a registration's; an update changes no "
                    "tag, assignTag and unassignTag do"
                ),
                code="schema.supplied_tags_at_registration",
                params={"table": input.table_name, "column": _tagged},
            )
        _stated = next((c.name for c in input.columns if c.tags is not None), None)
        if _stated is not None:  # REQ-2282
            return MutationResult(
                success=False,
                message=(
                    f"Column {_stated!r}: tags is a registration's; an update changes no tag, "
                    "assignTag and unassignTag do"
                ),
                code="schema.tags_at_registration",
                params={"table": input.table_name, "column": _stated},
            )
        from provisa.api.admin import materialize_right

        _read_at = input.version
        _sent = request_payload(input)  # REQ-2516: what a request to make this save keeps
        if requested is None:
            _governance_sets = governance_sets(info, input)  # REQ-1958: of the input as sent
            _editor, input = await require_table_save(info, input)  # REQ-1944
        else:
            _governance_sets, _editor = [], True
            async with (await _get_pool()).acquire() as _rconn:
                input = await materialize_right.resolved_change(
                    cast("Connection", _rconn), input, requested
                )
        from provisa.api.admin._read_version import (
            removed_table,
            stale_table,
            version_missing,
        )

        if _read_at is None:
            return version_missing(input)  # REQ-2307
        from provisa.api.admin._left_out import keep_left_out, null_setting, register_left_out
        from provisa.api.admin._table_ops import (
            land_transform_view,
            write_out_graph_tables,
            write_out_pivots,
        )
        from provisa.api.admin._table_settings import null_refused
        from provisa.core.repositories import table as table_repo

        _null = null_setting(input)
        if _null is not None:
            return null_refused(_null)
        _asked: str | None = None  # REQ-2516: set once the save's own SQL is settled
        pool = await _get_pool()
        async with pool.acquire() as _hconn:
            _stored = await table_repo.get_by_name(
                cast("Connection", _hconn), input.source_id, input.schema_name, input.table_name
            )
        # REQ-1320: an update keeps what it leaves out, before any step reads the input. A table
        # no longer registered keeps nothing; the save refuses it by name below.
        _kept_metrics = None
        if _stored is None:
            register_left_out(input)
        else:
            _kept_metrics = keep_left_out(input, _stored)
        _graph_refused = await asyncio.to_thread(write_out_graph_tables, info, input)  # REQ-2515
        if _graph_refused is not None:
            return _graph_refused
        _pivot_refused = await write_out_pivots(pool, input)  # REQ-2474
        if _pivot_refused is not None:
            return _pivot_refused
        land_transform_view(input)  # REQ-2131: a view applying a column transform is landed
        columns, _col_err = await _build_columns_for_input(pool, input)
        if _col_err is not None:
            return _col_err
        _field_refusal = await column_field_refusal(pool, input, columns)
        if _field_refusal is not None:
            return _field_refusal
        from provisa.api.admin.code_resolver import held_by_set

        _held = held_by_set(_stored, "table", input.table_name)  # REQ-2249
        if _held is not None:
            return _held
        if _stored is not None and input.computed_columns is strawberry.UNSET:
            # REQ-2378: an update that leaves the computed columns out keeps the stored ones,
            # checked again against the columns it saves.
            input.computed_columns = [
                ComputedColumnInput(name=c["name"], expression=c["expression"])
                for c in _stored["computed_columns"]
            ]
        # REQ-957/964: reject a non-deterministic / unsafe preprocess hook at registration.
        from provisa.mv.preprocess import validate_preprocess

        try:
            validate_preprocess(input.mv_preprocess)
        except ValueError as _pp_err:
            return MutationResult(success=False, message=str(_pp_err))
        from provisa.api.admin.schema_mutation_ops import incremental_refused

        _incremental = await incremental_refused(input)  # REQ-2249
        if _incremental is not None:
            return _incremental
        # REQ-2066: the window a read of the table (a materialized view's) is judged by is parsed when
        # it is saved, as the load management save does; one that does not parse is refused here. ""
        # is no window (as scheduled_refresh reads it); a table naming no zone takes its source's, and
        # only the spec is checked here, so any valid zone checks it.
        window_err = _parsed_off_peak(input.off_peak_window or None, input.off_peak_tz or "UTC")
        if window_err is not None:
            return window_err
        try:
            model = _table_model_from_input(input, columns, input.alias)
        except ValueError as _map_err:  # REQ-1318, REQ-2378: a refused view spec or computed column
            return MutationResult(success=False, message=str(_map_err))
        if _kept_metrics is not None:
            # REQ-1318: the view stays composed of its metrics; its SQL is what they compiled to.
            from provisa.core.models import ViewMetricsSpec

            model.view_metrics = ViewMetricsSpec(**_kept_metrics)
        try:
            async with pool.acquire() as conn:
                _conn = cast("Connection", conn)
                async with _conn.transaction():
                    # REQ-2438: the metrics that read the table, by its names before and after.
                    _compiled = await MetricCheck.begin(
                        _conn,
                        await table_save_reads(
                            _conn, input.source_id, input.schema_name, input.table_name, input.alias
                        ),
                    )
                    from provisa.api.admin.domain_guard import (
                        require_current_domain,
                        require_move_rules,
                    )

                    if requested is None:
                        await require_current_domain(info, _conn, model)  # REQ-1531
                    from provisa.core.object_version import (
                        TABLE,
                        ObjectGone,
                        StaleVersion,
                        stored_version,
                    )

                    # REQ-2307: in the transaction that stores the save, and before any check that
                    # reads the stored table, which another editor may have changed.
                    try:
                        await table_repo.require_read_version(
                            _conn, model, _read_at, grants_sent=carried(input.write_grants)
                        )
                    except StaleVersion as _stale:
                        raise TableSaveRefused(stale_table(info, input, _stale))
                    except ObjectGone:
                        raise TableSaveRefused(removed_table(input))
                    # REQ-1531: a move to another domain checks the table's row rules again.
                    _moved_from = await require_move_rules(info, _conn, model)
                    from provisa.api.admin._parameter_guard import source_parameter_refusal

                    _param_refusal = await source_parameter_refusal(_conn, model)  # REQ-1986
                    if _param_refusal is not None:
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=_param_refusal,
                                code="schema.parameter_set_by_source",
                                params={"table": model.table_name},
                            )
                        )
                    from provisa.api.admin._function_table import derived_edit_refusal

                    _derived_refusal = await derived_edit_refusal(_conn, model)  # REQ-1986
                    if _derived_refusal is not None:
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=_derived_refusal,
                                code="schema.table_derived_from_function",
                                params={"table": model.table_name},
                            )
                        )
                    from provisa.api.admin._generated_view import generated_sql_refusal

                    _generated_refusal = await generated_sql_refusal(_conn, model)  # REQ-2281
                    if _generated_refusal is not None:
                        raise TableSaveRefused(_generated_refusal)
                    from provisa.api.admin._query_api_registration import pipeline_table_refusal

                    _pipeline_refusal = await pipeline_table_refusal(_conn, model)  # REQ-1980
                    if _pipeline_refusal is not None:
                        raise TableSaveRefused(_pipeline_refusal)
                    # REQ-1443: same contract-driven derivation the register path and the YAML loader run.
                    from provisa.api.admin._dq_registration import apply_dq_registration

                    try:
                        await apply_dq_registration(_conn, model)
                        # REQ-1934: a profile result table's derivation, and a table's profiler membership.
                        from provisa.profiler.registration import (
                            apply_registration,
                            profile_reach_refusal,
                        )
                        from provisa.api.admin.catalog_scope import catalog_scope
                        from provisa.api.admin.read_rights import serves_every_column

                        _scope = catalog_scope(info)

                        async def _serves_all(table_id: int) -> bool:
                            return await serves_every_column(_conn, _scope, table_id)

                        # REQ-2152 (Q6a): profiling a table takes reading all of it.
                        _reach = await profile_reach_refusal(_conn, model, _serves_all)
                        if _reach is not None:
                            raise ValueError(_reach)
                        await apply_registration(_conn, model)
                    except ValueError as _dq_err:
                        raise TableSaveRefused(MutationResult(success=False, message=str(_dq_err)))
                    from provisa.api.admin.region_defaults import kept_placement

                    model.region, _stored_withdrawn = await kept_placement(_conn, model)  # REQ-1921
                    _stored_region = model.region
                    _conflict = await _domain_table_conflict(
                        _conn,
                        model.domain_id,
                        model.table_name,
                        model.source_id,
                        model.schema_name,
                        input.alias,
                    )
                    if _conflict:
                        raise TableSaveRefused(MutationResult(success=False, message=_conflict))
                    # REQ-1907/REQ-318: an update does not take cache_ttl / row_materialize / pagination
                    # -- they are saved through updateTableCache / updateTablePaging -- so the upsert
                    # keeps the stored values; role_ttl and replicate likewise unless the input
                    # carries them (REQ-2109, applied just below).
                    _kept = await _conn.execute_core(
                        select(
                            registered_tables.c.cache_ttl,
                            registered_tables.c.role_ttl,
                            registered_tables.c.row_materialize,
                            registered_tables.c.replicate,
                            registered_tables.c.pagination,
                        ).where(
                            (registered_tables.c.source_id == model.source_id)
                            & (registered_tables.c.schema_name == model.schema_name)
                            & (registered_tables.c.table_name == model.table_name)
                        )
                    )
                    _kept_row = _kept.fetchone()
                    if _kept_row is not None:
                        model.cache_ttl = _kept_row.cache_ttl
                        model.role_ttl = dict(_kept_row.role_ttl)
                        model.pagination = stored_paging(_kept_row.pagination)
                        model.row_materialize = bool(_kept_row.row_materialize)
                        # replicate is saved through updateTableReplicate, never by this upsert: the
                        # stored value is kept (and is the one the checks below judge).
                        model.replicate = _kept_row.replicate
                    # REQ-2109: the settings the update carries replace the stored ones, checked as
                    # their own mutations check them; one refused refuses the whole update.
                    model = await with_carried_settings(info, _conn, input, model)
                    _lp_refusal = await load_protection_refusal(_conn, model)  # REQ-1141
                    if _lp_refusal is not None:
                        raise TableSaveRefused(_lp_refusal)
                    _fc_refusal = await freshness_command_refusal(  # REQ-858
                        _conn,
                        model,
                        is_view=model.view_sql is not None or model.view_metrics is not None,
                    )
                    if _fc_refusal is not None:
                        raise TableSaveRefused(_fc_refusal)
                    if model.view_metrics is not None and model.view_sql is None:
                        # REQ-1318: metrics given to the view are compiled, as a registration's are.
                        from provisa.api.admin import _metric_views

                        try:
                            model.view_sql = await _metric_views.compile_view_metrics_sql(
                                _conn, model.view_metrics
                            )
                        except ValueError as _vm_err:
                            raise TableSaveRefused(
                                MutationResult(success=False, message=str(_vm_err))
                            )
                        input.view_sql = model.view_sql
                    if input.view_sql and input.materialize:
                        # REQ-964, REQ-2109: the view's definition is judged before the save commits, so a
                        # refused one leaves nothing saved.
                        try:
                            check_view_mv(
                                input.table_name,
                                input.view_sql,
                                consistency=input.mv_consistency,
                                preprocess=input.mv_preprocess,
                                business_key=list(input.business_key),
                                persist=input.mv_persist,
                            )
                        except ValueError as _mv_err:
                            raise TableSaveRefused(
                                MutationResult(success=False, message=str(_mv_err))
                            )
                    # REQ-2516: what the save needs the right to materialize views for, now that the
                    # view's SQL is settled.
                    _asked = materialize_right.asked(
                        await materialize_right.as_landed(_conn, _stored),
                        input.view_sql,
                        input.materialize,
                    )
                    _ttl_refusal = await landing_ttl_refusal(
                        _conn,
                        model.source_id,
                        table=TableTtl(
                            model.schema_name,
                            model.table_name,
                            model.change_signal,
                            model.cache_ttl,
                            model.materialize,
                            model.row_materialize,
                            model.replicate,
                            model.load_protected,
                            model.freshness_gate,
                        ),
                    )
                    if _ttl_refusal is not None:
                        raise TableSaveRefused(_ttl_refusal)
                    _row_refusal = await row_materialize_save_refusal(  # REQ-1865
                        _conn,
                        model.source_id,
                        model.table_name,
                        model.row_materialize,
                        [c.name for c in model.columns if c.is_primary_key],
                        model,
                    )
                    if _row_refusal is not None:
                        raise TableSaveRefused(_row_refusal)
                    from provisa.api.admin._change_feed import table_change_feed_refusal

                    _feed_refusal = await table_change_feed_refusal(  # REQ-1861
                        _conn,
                        model.source_id,
                        model.change_signal,
                        kafka_topic=model.live.kafka.topic
                        if model.live and model.live.kafka
                        else None,
                        table_name=model.table_name,
                    )
                    if _feed_refusal is not None:
                        raise TableSaveRefused(_feed_refusal)
                    from provisa.api.admin._file_glob import (
                        table_file_glob_refusal,
                        table_outside_source_glob_refusal,
                    )

                    _glob_refusal = await table_file_glob_refusal(
                        _conn, model
                    ) or await table_outside_source_glob_refusal(_conn, model)  # REQ-788
                    if _glob_refusal is not None:
                        raise TableSaveRefused(_glob_refusal)
                    from provisa.api.app import state as _app_state

                    # REQ-1981: its format, from the source, decides the writes it takes.
                    from provisa.api.admin.introspect import (
                        record_source_definition,
                        record_table_format,
                    )

                    await record_table_format(model, _app_state.source_types.get(model.source_id))
                    # REQ-2230: its definition, from the source, contributes its lineage.
                    await record_source_definition(
                        model, _app_state.source_types.get(model.source_id)
                    )
                    from provisa.api.admin._import_set import jira_form_refusal

                    _form_refusal = await jira_form_refusal(  # REQ-2069
                        _app_state.source_types.get(model.source_id), model
                    )
                    if _form_refusal is not None:
                        raise TableSaveRefused(_form_refusal)

                    from provisa.api.admin._import_set import table_import_set_refusal

                    _import_set_refusal = await table_import_set_refusal(_conn, model)  # REQ-1954
                    if _import_set_refusal is not None:
                        raise TableSaveRefused(_import_set_refusal)
                    from provisa.api.admin._import_set import table_arguments_refusal

                    _arguments_refusal = await table_arguments_refusal(_conn, model)  # REQ-2061
                    if _arguments_refusal is not None:
                        raise TableSaveRefused(_arguments_refusal)
                    from provisa.api.admin._fake_guard import table_fake_refusal

                    _fake_refusal = await table_fake_refusal(_conn, model)  # REQ-1494
                    if _fake_refusal is not None:
                        raise TableSaveRefused(_fake_refusal)
                    from provisa.api.admin._delta_guard import table_delta_refusal

                    _delta_refusal = await table_delta_refusal(_conn, model)  # REQ-874
                    if _delta_refusal is not None:
                        raise TableSaveRefused(_delta_refusal)
                    from provisa.api.admin._hiding_guard import table_hiding_refusal

                    _hiding_refusal = (
                        await table_hiding_refusal(  # REQ-1943, REQ-1944
                            info, _conn, model, editor=_editor
                        )
                        if requested is None
                        else None
                    )
                    if _hiding_refusal is not None:
                        raise TableSaveRefused(_hiding_refusal)
                    refuse_governance_sets(_governance_sets)  # REQ-1958
                    try:
                        model = await keep_uncarried(_conn, input, model)  # REQ-1919, REQ-2109
                        from provisa.api.admin._declared_keys import registration_keys

                        from provisa.api.admin._query_api_registration import registration_manifest

                        # REQ-2170: the keys its source declares are recorded with the input's; REQ-1375
                        # (amended 2026-12-09): a code table's tags with the code it was checked against.
                        from provisa.mv import source_rules, source_tags

                        _rules_before = await source_rules.stored_rules(_conn)
                        _tags_before = await source_tags.derived_columns(_conn)  # REQ-1375
                        table_id = await table_repo.upsert(
                            _conn,
                            model,
                            declared=await registration_keys(model),
                            manifest=await registration_manifest(_conn, model),
                            confirmed=input.confirmed,  # REQ-1969
                        )
                        # REQ-1922: a column added to a materialized view, and each of one made so,
                        # starts with its sources' masks and hidden columns.
                        if table_id is not None:
                            await source_rules.copy_source_rules(
                                _conn, _rules_before, only=table_id
                            )
                            await source_tags.copy_source_tags(
                                _conn,
                                _tags_before,
                                only=table_id,
                                declined=declined_by_column(input.declined_tags),
                            )
                        if _moved_from is not None and table_id is not None:
                            from provisa.api.admin.domain_guard import (
                                review_moved_relationships,
                            )

                            # REQ-1531: and its relationships, once it sits in the new domain.
                            await review_moved_relationships(_conn, table_id)
                    except glossary_repo.TermIsClass as _class:
                        # REQ-2141: a column named for a class term is not claimed by it; REQ-2152: only
                        # the tables the caller reads are named.
                        from provisa.api.admin.read_rights import reader_for, told_glossary_refusal

                        _said, _tables = await told_glossary_refusal(
                            _conn, reader_for(info), _class
                        )
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=_said,
                                code="glossary.term_is_class",
                                params={"term": _class.term, "tables": _tables},
                            )
                        )
                    except TagNotCopied as _tag:  # REQ-1375
                        raise TableSaveRefused(
                            MutationResult(
                                success=False, message=str(_tag), code=_tag.code, params=_tag.params
                            )
                        )
                    except EntityRefused as _shape:
                        # REQ-2281: a table marked as an MDM mapping without the canonical MDM crosswalk
                        # table's columns is not saved; the missing column is named.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_shape),
                                code=_shape.code,
                                params=dict(_shape.params),
                            )
                        )
                    except (ViewCallsAgent, ViewCallsServer) as _calls:
                        # REQ-2478: a view calls no agent; refused at save, naming both.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_calls),
                                code=_calls.code,
                                params=dict(_calls.params),
                            )
                        )
                    except table_repo.ViewLoopRefused as _loop:
                        # REQ-1918: a view that would read itself through other views is refused at save.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_loop),
                                code="schema.view_reads_itself",
                                params={"view": _loop.loop[0], "loop": _loop.loop},
                            )
                        )
                    except MaskUnreachable as _mask:
                        # REQ-2059: a mask list holding an entry no reader can reach is not saved.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_mask),
                                code="schema.mask_unreachable",
                                params={
                                    "table": model.table_name,
                                    "column": _mask.column,
                                    "entries": _mask.entries,
                                },
                            )
                        )
                    except MaskConstantNotText as _const:
                        # REQ-2131: a constant other than NULL on a non-text column reads as NULL; not saved.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_const),
                                code="schema.mask_constant_not_text",
                                params={
                                    "table": model.table_name,
                                    "column": _const.column,
                                    "type": _const.data_type,
                                },
                            )
                        )
                    except table_repo.SubtypeRefused as _sub:
                        # REQ-2171: a subtype is saved only with the base it is a subtype of.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_sub),
                                code="schema.subtype_invalid",
                                params={
                                    "table": _sub.table_name,
                                    "column": _sub.column,
                                    "declared": _sub.declared,
                                    "type": _sub.data_type,
                                },
                            )
                        )
                    except table_repo.NumericSizeRefused as _size:
                        # REQ-1961: a size no numeric can have is not saved; the column is named.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_size),
                                code="schema.numeric_size_invalid",
                                params={
                                    "table": _size.table_name,
                                    "column": _size.column,
                                    "declared": _size.declared,
                                },
                            )
                        )
                    except KeyColumnUnsized as _key:  # REQ-826: a key column declares its size
                        raise TableSaveRefused(_ops.key_column_unsized_result(_key))
                    except table_repo.ColumnDropRefused as _drop:
                        # REQ-1918, REQ-1969: a column something still refers to is not dropped,
                        # or is dropped only on confirmation.
                        raise TableSaveRefused(await _ops.column_drop_refusal(info, _conn, _drop))
                    except LabelClash as _clash:
                        # REQ-572: a label never names both a domain and a table; both are named.
                        raise TableSaveRefused(label_clash_result(_clash))
                    except RetiredNameTaken as _retired:
                        # REQ-2248: a retired name stays taken; the retired object is named.
                        raise TableSaveRefused(retired_name_result(_retired))
                    except SqlAddressTaken as _taken:
                        # REQ-1933: one SQL address per table in a domain; the table that holds it is named.
                        raise TableSaveRefused(
                            MutationResult(
                                success=False,
                                message=str(_taken),
                                code="schema.sql_address_taken",
                                params={
                                    "domain": _taken.domain_id,
                                    "address": _taken.address,
                                    "holder": _taken.holder,
                                },
                            )
                        )
                    assert table_id is not None  # the upsert returns the id it wrote
                    await save_carried_after_store(_conn, input, model, table_id)  # REQ-2109
                    from provisa.api.admin._query_api_registration import (
                        is_quickbooks_source,
                    )

                    if model.query_template or await is_quickbooks_source(_conn, model.source_id):
                        # REQ-1670/REQ-1683: an edited query re-persists the endpoint the table
                        # serves from; REQ-2197: so do a QuickBooks table's edited columns.
                        from provisa.api.admin._query_api_registration import (
                            persist_query_api_registration,
                        )

                        _neo_err = await persist_query_api_registration(_conn, model)
                        if _neo_err is not None:
                            raise TableSaveRefused(_neo_err)
                    # REQ-316/REQ-318: an OpenAPI table's endpoint row follows its registration.
                    from provisa.api.admin._openapi_table_registration import (
                        persist_openapi_endpoint,
                    )
                    from provisa.api.app import state as _app_state

                    _oa_err = await persist_openapi_endpoint(_app_state, _conn, model)
                    if _oa_err is not None:
                        raise TableSaveRefused(_oa_err)
                    if table_id is not None:
                        await table_repo.update_values(
                            _conn,
                            table_id,
                            {
                                "enable_aggregates": input.enable_aggregates,
                                "enable_group_by": input.enable_group_by,
                            },
                        )
                    # REQ-020: a column change may invalidate a relationship's join field — flag
                    # any relationship whose join column on this table is no longer present.
                    from provisa.core.repositories import relationship as _rel_repo

                    if table_id is not None:
                        await _rel_repo.mark_relationships_for_review(
                            _conn, table_id, [c.name for c in model.columns]
                        )
                    # REQ-2109: the region, row rules and paging the update carries; paging last,
                    # as the endpoint this process serves the table from takes it too.
                    await save_carried_region(
                        info,
                        _conn,
                        input,
                        table_id,
                        stored_region=_stored_region,
                    )
                    await save_row_rules(info, _conn, input, model)
                    if _asked is not None:
                        # REQ-2516: after the save's own checks, so what is requested is a save they
                        # allow. Its domains are read as the model stands with the save in it.
                        _where = await materialize_right.domains_asked(_conn, input)
                        _where |= {_stored["domain_id"]} if _stored is not None else set()
                        if not materialize_right.holds(_writer_identity(info), _app_state, _where):
                            raise _NeedsMaterializeRight(_where)
                    await save_carried_paging(_conn, input, table_id)
                    # REQ-2438: a rename or a dropped join leaves no metric that does not compile.
                    try:
                        await _compiled.require(_conn)
                    except MetricNotCompiled as _broken:
                        raise TableSaveRefused(await metric_refusal(info, _conn, _broken))
                    # REQ-2307: what the editor sends with its next save of the table.
                    _version = await stored_version(_conn, TABLE, table_id)
        except TableSaveRefused as _refused:
            # The transaction rolled back: nothing of the save is stored.
            return _refused.result
        except _NeedsMaterializeRight as _needs:  # REQ-2516: rolled back too
            if requested is not None:
                return materialize_right.refused(input.table_name, _needs.domains)
            assert _stored is not None and _asked is not None  # a change to a stored view
            return await materialize_right.queue_change(info, input, _sent, _stored, _asked, notes)
        if input.view_sql and input.materialize:
            try:
                await _sync_view_mv(
                    input.table_name,
                    input.view_sql,
                    input.mv_refresh_interval,
                    input.change_signal,
                    schema_name=model.schema_name,
                    debounce_quiet=input.mv_debounce_quiet,  # REQ-963
                    debounce_max_delay=input.mv_debounce_max_delay,  # REQ-963
                    consistency=input.mv_consistency,  # REQ-879
                    preprocess=input.mv_preprocess,  # REQ-957
                    hold_on_failing_checks=input.mv_hold_on_failing_checks,  # REQ-2133
                    table_id=table_id,  # REQ-2133
                    product_ids=await _view_products(table_id),  # REQ-2133, REQ-1634
                    business_key=list(input.business_key),  # REQ-2109
                    valid_time=input.valid_time,  # REQ-2109
                    recorded_time=input.recorded_time,  # REQ-2109
                    bitemporal_columns=[c.name for c in model.columns],
                    persist=input.mv_persist,  # REQ-965
                    primary_key=list(input.mv_primary_key),  # REQ-970
                    incremental=input.mv_incremental,  # REQ-969
                    rebuild_every=input.mv_rebuild_every,  # REQ-2249
                    calendar=input.mv_calendar,  # REQ-962
                    grain=input.mv_grain,  # REQ-962/1168
                    allowed_lateness=input.mv_allowed_lateness,  # REQ-961
                    expected_events=input.mv_expected_events,  # REQ-961
                    business_day_grain=input.mv_business_day_grain,  # REQ-962
                    # REQ-1921: built only while in service, not withdrawn.
                    withdrawn=_stored_withdrawn,
                    region=model.region,  # REQ-1921
                )
            except ValueError as _det_err:  # REQ-964: reject non-deterministic MV SQL
                return MutationResult(success=False, message=str(_det_err))
        elif not input.materialize:
            _remove_view_mv(model.schema_name, input.table_name)
        # REQ-1914: a Save of the table as it is stored changed nothing the build reads. A
        # materialized view's always builds: its build was registered again above with the SQL as
        # written, and the refresh below runs what the model's build compiles it to.
        await _rebuild_schemas(if_stale=not (input.view_sql and input.materialize))
        # Materialize + wire a (re)materialized view immediately — FRESH now, not STALE-until-restart.
        if input.view_sql and input.materialize and not _stored_withdrawn:
            from provisa.api.admin.schema_common import activate_view_mv

            await activate_view_mv(model.schema_name, input.table_name)
        from provisa.dq.scan import reschedule_org_checkers

        await reschedule_org_checkers()  # REQ-1443: a checker table's job follows its edit
        return MutationResult(
            success=True,
            message=f"Table {input.table_name!r} updated (id={table_id})",
            code="schema.table_updated",
            params={"table": input.table_name, "id": table_id, "version": _version},
        )

    @strawberry.mutation
    async def delete_table(self, info: StrawberryInfo, id: int) -> MutationResult:  # REQ-1531
        # REQ-1531: deleting a registration is a change to the domain that holds it, so it asks the
        # same question register/update ask. The id names the object, so the domain is looked up.
        require_capability(info, "table_registration")
        _unread = await _table_unread(info, id)  # REQ-2152
        if _unread is not None:
            return _unread
        from provisa.api.admin.domain_guard import DomainLookupError, require_table_domain
        from provisa.core.repositories import table as table_repo

        pool = await _get_pool()
        async with pool.acquire() as conn:
            try:
                await require_table_domain(info, cast("Connection", conn), id)
            except DomainLookupError:
                return MutationResult(
                    success=False,
                    message=f"Table {id} not found",
                    code="schema.table_not_found",
                    params={"table": id},
                )
            from provisa.api.admin.code_resolver import held_by_set

            _stored = await table_repo.get(cast("Connection", conn), id)
            _held = held_by_set(_stored, "table", (_stored or {}).get("table_name", str(id)))
            if _held is not None:  # REQ-2249
                return _held
            from provisa.core.table_log import held_kind

            if _stored is not None and held_kind(_stored) is not None:  # REQ-2451
                return MutationResult(
                    success=False,
                    message=(
                        f"Table {_stored['table_name']!r} is the log source "
                        f"{_stored['source_id']!r} holds: switch the log off at that source"
                    ),
                    code="schema.table_is_a_sources_log",
                    params={"name": _stored["table_name"], "source": _stored["source_id"]},
                )
            from provisa.api.admin._function_table import derived_delete_refusal

            _derived = (
                None
                if _stored is None
                else await derived_delete_refusal(cast("Connection", conn), _stored)
            )
            if _derived is not None:  # REQ-1986
                return MutationResult(
                    success=False,
                    message=_derived,
                    code="schema.table_derived_from_function",
                    params={"table": id, "name": (_stored or {}).get("table_name")},
                )
            try:
                async with cast("Connection", conn).transaction():
                    _compiled = await MetricCheck.begin(cast("Connection", conn))  # REQ-2438
                    deleted = await table_repo.delete(cast("Connection", conn), id)
                    await _compiled.require(cast("Connection", conn))
            except MetricNotCompiled as _broken:  # one that reads it through an entity's view
                return await metric_refusal(info, cast("Connection", conn), _broken)
            except table_repo.TableDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(cast("Connection", conn), reader_for(info), refused)
                # REQ-1918: nothing is removed; every dependent is named.
                return MutationResult(
                    success=False,
                    message=_said,
                    code="schema.table_has_dependents",
                    params={
                        "table": id,
                        "name": refused.name,
                        "dependents": _named,
                    },
                )
        if deleted:
            # Data kept for the table outside the control plane. What exists today is removed
            # here: the response-cache entries indexed under it and its hot-tier rows. Its
            # replica, row-level rows and a view's storage relation are not removed yet — that
            # waits for the replica state's own removal path.
            from provisa.api.app import state
            from provisa.cache.tenancy import invalidate_tables

            await invalidate_tables(state, [id])
            if state.hot_manager is not None:
                await state.hot_manager.invalidate(id)
            await _rebuild_schemas()
            from provisa.dq.scan import reschedule_org_checkers

            await reschedule_org_checkers()  # REQ-1443: a deleted checker table stops scanning
            return MutationResult(
                success=True,
                message=f"Table {id} deleted",
                code="schema.table_deleted",
                params={"table": id},
            )
        return MutationResult(
            success=False,
            message=f"Table {id} not found",
            code="schema.table_not_found",
            params={"table": id},
        )

    @strawberry.mutation
    async def delete_tables(
        self, info: StrawberryInfo, ids: list[int]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several tables deleted in one call, each by deleteTable."""
        from provisa.api.admin._bulk_delete import delete_each
        from provisa.core.repositories import table as table_repo

        # The right deleteTable needs, asked once before any table is attempted.
        require_capability(info, "table_registration")
        pool = await _get_pool()

        async def _name(table_id: int) -> str:
            async with pool.acquire() as conn:
                found = await table_repo.get(cast("Connection", conn), table_id)
            # A table that is not registered has no name but the id it was asked by; its own
            # delete then refuses it as not found.
            return str(table_id) if found is None else found["table_name"]

        return await delete_each(
            ids, _name, lambda table_id: _single().delete_table(info, table_id)
        )

    @strawberry.mutation
    async def delete_relationships(
        self, info: StrawberryInfo, ids: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several relationships deleted in one call, each by deleteRelationship."""
        from provisa.api.admin._bulk_delete import delete_each, relationship_name

        require_capability(info, "create_relationship")
        return await delete_each(
            ids, relationship_name, lambda i: _single().delete_relationship(info, i)
        )

    @strawberry.mutation
    async def delete_metrics(
        self, info: StrawberryInfo, names: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several metrics deleted in one call, each by deleteMetric."""
        from provisa.api.admin._bulk_delete import delete_each, same_name

        require_capability(info, "create_view")  # REQ-1327
        return await delete_each(names, same_name, lambda n: _single().delete_metric(info, n))

    @strawberry.mutation
    async def delete_sources(
        self, info: StrawberryInfo, ids: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several sources deleted in one call, each by deleteSource."""
        from provisa.api.admin._bulk_delete import delete_each, same_name

        require_capability(info, "source_registration")
        return await delete_each(ids, same_name, lambda i: _single().delete_source(info, i))

    @strawberry.mutation
    async def delete_roles(
        self, info: StrawberryInfo, ids: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several roles deleted in one call, each by deleteRole."""
        from provisa.api.admin._bulk_delete import delete_each, same_name

        require_capability(info, "user_management")
        return await delete_each(ids, same_name, lambda i: _single().delete_role(info, i))

    @strawberry.mutation
    async def delete_domains(
        self, info: StrawberryInfo, ids: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several domains deleted in one call, each by deleteDomain."""
        from provisa.api.admin._bulk_delete import delete_each, same_name

        require_capability(info, "org_settings")
        return await delete_each(ids, same_name, lambda i: _single().delete_domain(info, i))

    @strawberry.mutation
    async def delete_data_products(
        self, info: StrawberryInfo, ids: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several data products deleted in one call, each by deleteDataProduct."""
        from provisa.api.admin._bulk_delete import delete_each, same_name

        require_capability(info, "data_product_rw")
        return await delete_each(ids, same_name, lambda i: _single().delete_data_product(info, i))

    @strawberry.mutation
    async def delete_tags(
        self, info: StrawberryInfo, ids: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several tags deleted in one call, each by deleteTag."""
        from provisa.api.admin._bulk_delete import delete_each, same_name

        _require_tag_editor(info)
        return await delete_each(ids, same_name, lambda i: _single().delete_tag(info, i))

    @strawberry.mutation
    async def delete_scheduled_tasks(
        self, info: StrawberryInfo, task_ids: list[str]
    ) -> BulkDeleteResult:  # REQ-2240
        """Several scheduled tasks deleted in one call, each by deleteScheduledTask."""
        from provisa.api.admin._bulk_delete import delete_each, scheduled_task_name

        require_capability(info, "query_development")  # REQ-1327: a trigger runs a statement
        return await delete_each(
            task_ids,
            scheduled_task_name,
            lambda i: _single().delete_scheduled_task(info, i),
        )

    @strawberry.mutation
    async def delete_role(self, info: StrawberryInfo, id: str) -> MutationResult:  # REQ-1531
        from provisa.api.admin.capabilities import require_capability
        from provisa.core.repositories import role as role_repo

        require_capability(info, "user_management")  # REQ-1531: see create_role
        from provisa.core.db import STANDARD_ROLES

        if id in STANDARD_ROLES:  # REQ-2155
            return MutationResult(
                success=False,
                message=f"Role {id!r} is a standard role and cannot be deleted",
                code="schema.role_standard_locked",
                params={"role": id},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            existing = await role_repo.list_all(cast("Connection", conn))
            for r in existing:
                if r["id"] == id:
                    # REQ-1531: removing a role is an act in every domain it reaches.
                    require_right_in_domains(info, "user_management", r["domain_access"])
            try:
                deleted = await role_repo.delete(cast("Connection", conn), id)
            except role_repo.RoleDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(cast("Connection", conn), reader_for(info), refused)
                # REQ-1918: refused while anything depends on the role, naming each dependent;
                # and for a role the deployment defines.
                return MutationResult(
                    success=False,
                    message=_said,
                    code=(
                        "schema.role_has_dependents"
                        if refused.reason == "dependents"
                        else "schema.role_is_system"
                    ),
                    params={
                        "role": id,
                        "dependents": _named,
                    },
                )
        if deleted:
            # state.contexts/schemas[role_id] must not survive a deleted role — see create_role's
            # matching rebuild for why this can't wait for an unrelated mutation.
            await _rebuild_schemas()
            return MutationResult(
                success=True,
                message=f"Role {id!r} deleted",
                code="schema.role_deleted",
                params={"role": id},
            )
        return MutationResult(
            success=False,
            message=f"Role {id!r} not found",
            code="schema.role_not_found",
            params={"role": id},
        )

    @strawberry.mutation
    async def revoke_role_from_table(
        self, info: StrawberryInfo, role_id: str, table_id: int
    ) -> MutationResult:  # REQ-1918
        """Take a role off every column grant of one table (read, write, unmasked), so the role
        can be deleted. A role the table does not grant is a success that changed nothing."""
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.admin.domain_guard import require_table_domain
        from provisa.core.repositories import grants

        require_capability(info, "table_registration")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            c = cast("Connection", conn)
            held = (
                await c.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.id == table_id)
                )
            ).fetchone()
            if held is None:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_id_not_found",
                    params={"id": table_id},
                )
            await require_table_domain(info, c, table_id)
            # REQ-2154: neither the acting role's own read nor a column's last reader is taken.
            from types import SimpleNamespace

            from provisa.api.admin._hiding_guard import grant_edit_refusal
            from provisa.api.admin.capabilities import acting_role_of
            from provisa.core.repositories.table import load_columns

            stored_columns = {col["column_name"]: col for col in await load_columns(c, table_id)}
            left = SimpleNamespace(
                columns=[
                    SimpleNamespace(
                        name=name,
                        visible_to=[r for r in col.get("visible_to") or () if r != role_id],
                    )
                    for name, col in stored_columns.items()
                ]
            )
            kept = grant_edit_refusal(stored_columns, left, acting_role_of(info))
            if kept is not None:
                return MutationResult(success=False, message=kept, code="schema.read_grant_kept")
            changed = await grants.revoke_from_table(c, table_id, role_id)
        if changed:
            await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"Role {role_id!r} removed from the grants of table {table_id}",
            code="schema.role_revoked_from_table",
            params={"role": role_id, "id": table_id},
        )

    @strawberry.mutation
    async def revoke_role_from_object(
        self, info: StrawberryInfo, role_id: str, kind: GrantKind, name: str
    ) -> MutationResult:  # REQ-1918
        """Take a role off a metric's, command's or webhook's assigned roles, so the role can be
        deleted. A role the object does not grant is a success that changed nothing."""
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.admin.domain_guard import metric_domains, require_domains
        from provisa.core.repositories import grants
        from provisa.core.schema_org import metrics, tracked_functions, tracked_webhooks

        # REQ-1327: a metric is authored on create_view; commands and webhooks on
        # table_registration.
        require_capability(
            info, "create_view" if kind == GrantKind.METRIC else "table_registration"
        )
        table = {
            GrantKind.METRIC: metrics,
            GrantKind.COMMAND: tracked_functions,
            GrantKind.WEBHOOK: tracked_webhooks,
        }[kind]
        object_kind = kind.value
        pool = await _get_pool()
        async with pool.acquire() as conn:
            c = cast("Connection", conn)
            row = (
                await c.execute_core(
                    select(
                        *[
                            table.c.name,
                            *([table.c.domain_id] if kind != GrantKind.METRIC else []),
                        ]
                    ).where(table.c.name == name)
                )
            ).fetchone()
            if row is None:
                return MutationResult(
                    success=False,
                    message=f"No {object_kind} named {name!r}",
                    code="schema.grant_object_not_found",
                    params={"kind": object_kind, "name": name},
                )
            if kind == GrantKind.METRIC:
                domains = await metric_domains(c, name)
                if domains is not None:
                    require_domains(info, domains)
            else:
                require_domains(info, [row.domain_id])
            changed = await grants.revoke_from_object(c, object_kind, name, role_id)
        if changed:
            await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"Role {role_id!r} removed from {object_kind} {name!r}",
            code="schema.role_revoked_from_object",
            params={"role": role_id, "kind": object_kind, "name": name},
        )

    @strawberry.mutation
    async def set_table_write_grants(
        self, info: StrawberryInfo, table_id: int, grants: list[WriteGrantInput]
    ) -> MutationResult:  # REQ-2074, REQ-1676
        """Make ``grants`` the table's whole set of write grants. Who may write which rows is
        governance as a row filter is, so it is gated the same way (masking_config in the
        table's domain), and each grant is checked against the table before anything is stored:
        its roles exist, its columns are the table's, one grant per role and operation, and its
        rows and check resolve against the table as a row filter must (REQ-1676)."""
        from pydantic import ValidationError

        from provisa.api.admin.capabilities import require_capability
        from provisa.core import model_change, model_uri
        from provisa.core.models import Column as ColumnModel
        from provisa.core.models import Table as TableModel
        from provisa.core.repositories import table as table_repo
        from provisa.core.repositories import write_grant as write_grant_repo

        require_capability(info, "masking_config")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            c = cast("Connection", conn)
            row = await table_repo.get(c, table_id)
            # REQ-2152: a table the caller is served no column of is answered as missing.
            if row is None or await _table_unread(info, table_id) is not None:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_id_not_found",
                    params={"id": table_id},
                )
            require_right_in_domains(info, "masking_config", {row["domain_id"]})
            # REQ-2152: a write grant names only columns the caller is served -- what it cannot
            # read it cannot grant. Refused naming no column.
            from provisa.api.admin._table_settings import write_grant_names
            from provisa.api.admin.catalog_scope import catalog_scope
            from provisa.api.admin.read_rights import served_columns_of

            served = await served_columns_of(c, catalog_scope(info), table_id)
            if served is not None and any(not write_grant_names(g) <= served for g in grants):
                return write_grant_invalid(
                    "a write grant names a column the acting role cannot read"
                )
            refusal = await write_grant_roles_refusal(c, grants)
            if refusal is not None:
                return refusal
            columns = await table_repo.load_columns(c, table_id)
            registry = await table_repo.list_all(c)
            naming = await rule_naming(c)
            unheld = await table_repo._control_plane_role_ids(c)
        try:
            models = write_grant_models(grants)
            # The table's own rules for its grants: one per role and operation, its columns.
            TableModel(
                source_id=row["source_id"],
                domain_id=row["domain_id"],
                schema_name=row["schema_name"],
                table_name=row["table_name"],
                columns=[ColumnModel(name=col["column_name"], visible_to=[]) for col in columns],
                write_grants=models,
            )
        except ValidationError as refused:
            return write_grant_invalid("; ".join(e["msg"] for e in refused.errors()))
        refusal = write_grant_predicates_refusal(table_id, models, registry, naming)
        if refusal is not None:
            return refusal
        model_change.name(  # REQ-1524
            "set write grants on",
            model_change.uri(
                model_uri.named_table_uri, row["domain_id"], row["alias"] or row["table_name"]
            ),
        )
        async with pool.acquire() as conn:
            await write_grant_repo.replace_for_table(
                cast("Connection", conn), table_id, models, unheld=unheld
            )
        await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"Write grants of table {table_id} saved",
            code="schema.write_grants_saved",
            params={"id": table_id, "count": len(models)},
        )

    @strawberry.mutation
    async def upsert_rls_rule(
        self, info: StrawberryInfo, input: RLSRuleInput
    ) -> MutationResult:  # REQ-041, REQ-402, REQ-1531, REQ-1676
        # REQ-1531: an RLS rule decides who sees which rows of a domain's tables. Writing one is the
        # masking surface, and it lands in a domain — named directly for a domain-level rule, or the
        # table's own for a table-level one.
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.admin.domain_guard import table_domain_by_name
        from provisa.core.models import RLSRule as RLSRuleModel

        require_capability(info, "masking_config")
        pool = await _get_pool()
        # A rule binds to a registered role: one naming no role, or a role that does not exist,
        # is refused with the reason here rather than by the role_id foreign key at insert.
        async with pool.acquire() as _rconn:
            _rule_refusal = await row_rule_refusal(
                cast("Connection", _rconn), input.role_id, input.description, input.rights
            )
        if _rule_refusal is not None:
            return _rule_refusal
        if input.action_name:  # REQ-1679: the target is a tracked function or webhook
            return await _upsert_action_rls_rule(info, input)
        if input.tag_id:  # REQ-1384: the target is every table carrying a tag
            return await _upsert_tag_rls_rule(info, input)
        if input.domain_id:
            require_right_in_domains(info, "masking_config", {input.domain_id})
        elif input.table_id:
            async with pool.acquire() as _gconn:
                _dom = await table_domain_by_name(cast("Connection", _gconn), input.table_id)
            if _dom is None:
                return MutationResult(
                    success=False,
                    message=f"Table not registered: {input.table_id}",
                    code="schema.table_not_found",
                    params={"table": input.table_id},
                )
            require_right_in_domains(info, "masking_config", {_dom})
        # REQ-1676: the predicate is parsed and resolved against the model here, at save, so a
        # rule the administrator cannot query with is refused with the reason instead of failing
        # closed for the role at its first query.
        from provisa.compiler.rls_validate import validate_rls_predicate
        from provisa.core.repositories import table as table_repo

        async with pool.acquire() as _vconn:
            registry = await table_repo.list_all(cast("Connection", _vconn))
            naming = await rule_naming(cast("Connection", _vconn))
        if input.domain_id:
            targets = [t for t in registry if t["domain_id"] == input.domain_id]
        else:
            targets = [t for t in registry if (t.get("alias") or t["table_name"]) == input.table_id]
        # REQ-2152: a row rule is written only over what the caller reads -- a table it is served
        # no column of is answered as unregistered, and a filter naming a column it is not served
        # is refused naming none.
        _unread = await _rule_beyond_reads(info, input, targets)
        if _unread is not None:
            return _unread
        if input.domain_id:
            # REQ-1363: a domain's rule is applied to the tables of every domain below it too, so
            # it is checked against them all.
            from provisa.compiler.rls_validate import domain_rule_targets
            from provisa.core.repositories import domain as domain_repo
            from provisa.security.domain_tree import parent_map

            async with pool.acquire() as _dconn:
                _parents = parent_map(await domain_repo.list_all(cast("Connection", _dconn)))
            targets = domain_rule_targets(input.domain_id, registry, _parents)
        from provisa.api.app import state  # noqa: PLC0415

        # REQ-1366: the org's catalogs, as the query path names its tables by.
        problem = validate_rls_predicate(
            input.filter_expr, targets, registry, state.source_catalogs, naming=naming
        )
        if problem is None and input.domain_id:
            problem = _domain_rule_action_problem(
                input.filter_expr, input.domain_id, input.role_id, state
            )
        if problem is not None:
            return MutationResult(
                success=False,
                message=problem,
                code="schema.rls_rule_invalid",
                params={"reason": problem},
            )
        model = RLSRuleModel(
            table_id=input.table_id or None,
            domain_id=input.domain_id or None,
            role_id=input.role_id,
            filter=input.filter_expr,
            description=input.description,
            why=input.why,  # REQ-2094
            rights=input.rights,  # REQ-2188
            id=input.id,
        )
        try:
            async with pool.acquire() as conn:
                await rls_repo.upsert(cast("Connection", conn), model, creating=input.creating)
        except rls_repo.RuleRightTaken as refused:
            return right_taken(refused)
        except ValueError as e:
            return MutationResult(success=False, message=str(e))
        # state.rls_contexts[role_id] is only ever populated by _rebuild_schemas's own
        # build_rls_context call — without this, a saved rule has no effect until an unrelated
        # mutation happens to trigger a rebuild first.
        await _rebuild_schemas()
        target = f"domain {input.domain_id!r}" if input.domain_id else f"table {input.table_id!r}"
        return MutationResult(
            success=True,
            message=f"RLS rule for {target} / role {input.role_id!r} saved",
            code="schema.rls_rule_saved_domain"
            if input.domain_id
            else "schema.rls_rule_saved_table",
            params=(
                {"domain": input.domain_id, "role": input.role_id}
                if input.domain_id
                else {"table": input.table_id, "role": input.role_id}
            ),
        )

    @strawberry.mutation
    async def delete_rls_rule(
        self,
        info: StrawberryInfo,
        role_id: str,
        table_id: Optional[int] = None,
        domain_id: Optional[str] = None,
        action_name: Optional[str] = None,
        tag_id: Optional[str] = None,
        id: Optional[int] = None,  # REQ-2188: this rule; none, every rule of the role here
    ) -> MutationResult:  # REQ-1531, REQ-1679, REQ-1384
        from provisa.api.admin.capabilities import require_capability
        from provisa.api.admin.domain_guard import table_domain

        require_capability(info, "masking_config")  # REQ-1531: see upsert_rls_rule
        pool = await _get_pool()
        async with pool.acquire() as conn:
            if tag_id:  # REQ-1384: gated on the domain of every table the tag is on
                require_right_in_domains(
                    info,
                    "masking_config",
                    {
                        t["domain_id"]
                        for t in await _tables_carrying(cast("Connection", conn), tag_id)
                    },
                )
            elif action_name:  # REQ-1679: gated on the action's domain
                from provisa.api.app import state

                action = state.tracked_functions.get(action_name) or (
                    getattr(state, "tracked_webhooks", None) or {}
                ).get(action_name)
                if action is not None and action.get("domain_id"):
                    require_right_in_domains(info, "masking_config", {action["domain_id"]})
            elif domain_id:
                require_right_in_domains(info, "masking_config", {domain_id})
            elif table_id is not None:
                require_right_in_domains(
                    info, "masking_config", {await table_domain(cast("Connection", conn), table_id)}
                )
        # REQ-2152: a rule on a table the caller is served no column of is answered as missing.
        if table_id is not None and await _table_unread(info, table_id) is not None:
            return MutationResult(
                success=False, message="RLS rule not found", code="schema.rls_rule_not_found"
            )
        async with pool.acquire() as conn:
            deleted = await rls_repo.delete(
                cast("Connection", conn),
                role_id,
                table_id=table_id,
                domain_id=domain_id,
                action_name=action_name,
                tag_id=tag_id,
                rule_id=id,
            )
        if deleted:
            # See upsert_rls_rule's matching rebuild — a deleted rule must stop being enforced
            # immediately, not wait for an unrelated mutation to refresh state.rls_contexts.
            await _rebuild_schemas()
            return MutationResult(
                success=True, message="RLS rule deleted", code="schema.rls_rule_deleted"
            )
        return MutationResult(
            success=False, message="RLS rule not found", code="schema.rls_rule_not_found"
        )

    @strawberry.mutation
    async def execute_creation_request(  # REQ-434, REQ-063, REQ-1948
        self, info: StrawberryInfo, request_id: int
    ) -> MutationResult:
        """REQ-434: a rights-holder carries out a creation request that has had its approvals.

        Refused until the request's required approvals are met; after that it serves to retry a
        creation that failed when the last approval was given."""
        from provisa.api.admin.access_requests import is_access_request
        from provisa.api.admin.capabilities import _identity_from_info
        from provisa.core.repositories import creation_request as cr_repo

        pool = await _get_pool()
        async with pool.acquire() as conn:
            req = await cr_repo.get(cast("Connection", conn), request_id)
        if req is None or req["status"] != "pending":
            return MutationResult(
                success=False,
                message="Request not found or already resolved",
                code="schema.request_not_pending",
            )
        if is_access_request(req) or is_materialize(req):  # REQ-2340, REQ-2516
            from provisa.api.admin.creation_requests_router import execute_request

            return await _decided_in_queue(
                lambda: execute_request(request_id, info.context["request"]),
                lambda _: _request_executed(request_id),
            )
        refusal = await _execution_refusal(info, req)
        if refusal is not None:
            return refusal
        result = await perform_request_creation(info, req)
        if not result.success:
            if result.code is not None:
                await _record_request_decision(
                    info, req, "execute", refusal=_rule_refusal(result.code, result.message)
                )
            return result

        identity = _identity_from_info(info)
        resolved_by = getattr(identity, "user_id", None) if identity is not None else None
        async with pool.acquire() as conn:
            await cr_repo.mark_executed(cast("Connection", conn), request_id, resolved_by)
        await request_carried_out(req)
        await _record_request_decision(info, req, "execute")
        return _request_executed(request_id)

    @strawberry.mutation
    async def approve_creation_request(  # REQ-434, REQ-063, REQ-1948
        self, info: StrawberryInfo, request_id: int
    ) -> MutationResult:
        """Approve a creation request: the REST queue's approve, asked over GraphQL.

        One implementation, so the rule, the refusals and the admin-trail entries are the same
        on both surfaces. The approval that completes the request's count creates what it asks
        for; ``params.status`` says whether this one did."""
        from provisa.api.admin.creation_requests_router import approve_request

        return await _decided_in_queue(
            lambda: approve_request(request_id, info.context["request"]),
            lambda row: MutationResult(
                success=True,
                message=f"Approved creation request #{request_id}",
                code="schema.request_approved",
                params={
                    "id": request_id,
                    "status": row["status"],
                    "waitingOn": row.get("waiting_on", []),
                },
            ),
        )

    @strawberry.mutation
    async def reject_creation_request(  # REQ-434, REQ-063, REQ-1948
        self, info: StrawberryInfo, request_id: int, reason: str
    ) -> MutationResult:
        """REQ-434/063: a rights-holder rejects a queued request with an actionable reason; the
        author of a request (any type but a relationship's) may take it back."""
        from provisa.api.admin import relationship_approvals as _rule
        from provisa.api.admin.capabilities import _identity_from_info, require_capability
        from provisa.core.repositories import creation_request as cr_repo

        if not reason or not reason.strip():
            return MutationResult(
                success=False,
                message="A rejection reason is required",
                code="schema.rejection_reason_required",
            )
        from provisa.api.admin.access_requests import is_access_request

        pool = await _get_pool()
        async with pool.acquire() as conn:
            req = await cr_repo.get(cast("Connection", conn), request_id)
        if req is not None and (
            is_access_request(req) or is_materialize(req)
        ):  # REQ-2340, REQ-2516
            from provisa.api.admin import creation_requests_router as queue

            return await _decided_in_queue(
                lambda: queue.reject(
                    request_id, queue.RejectBody(reason=reason), info.context["request"]
                ),
                lambda _: _request_rejected(request_id),
            )
        async with pool.acquire() as conn:
            if req is None or req["status"] != "pending":
                return MutationResult(
                    success=False,
                    message="Request not found or already resolved",
                    code="schema.request_not_pending",
                )
            if req["request_type"] == "relationship":
                # REQ-1948: a rejection comes from any user who could approve.
                refusal = await _relationship_decision_refusal(info, req, executing=False)
                if refusal is not None:
                    return refusal
            identity = _identity_from_info(info)
            resolved_by = getattr(identity, "user_id", None) if identity is not None else None
            # Its author may take a request back; anyone else needs the right that decides it.
            withdrawn = _rule.is_withdrawal(
                request_type=req["request_type"],
                user_id=resolved_by,
                requested_by=req["requested_by"],
            )
            if req["request_type"] != "relationship" and not withdrawn:
                from provisa.api.admin.request_queue import deciding_right

                try:
                    require_capability(info, deciding_right(req["request_type"]))
                except PermissionError as e:
                    return MutationResult(success=False, message=str(e))
            await cr_repo.mark_rejected(
                cast("Connection", conn), request_id, reason.strip(), resolved_by
            )
        await _record_request_decision(info, req, "withdraw" if withdrawn else "reject")
        return _request_rejected(request_id)

    @strawberry.mutation
    async def create_relationship(  # REQ-019, REQ-020, REQ-366, REQ-434
        self, info: StrawberryInfo, input: RelationshipInput
    ) -> MutationResult:
        return await _save_relationship_as_caller(info, input, creating=True)

    @strawberry.mutation
    async def create_relationships(  # REQ-019, REQ-1914
        self, info: StrawberryInfo, inputs: list[RelationshipInput]
    ) -> list[RelationshipOutcome]:
        """Several relationships created in one action, each by createRelationship's own body,
        the schema built once at the end. Not all or nothing: each answers for itself."""
        return await _create_relationships_as_caller(info, inputs)

    @strawberry.mutation
    async def update_relationship(  # REQ-019, REQ-020
        self, info: StrawberryInfo, input: RelationshipInput
    ) -> MutationResult:
        return await _save_relationship_as_caller(info, input, creating=False)

    @strawberry.mutation
    async def join_through(  # REQ-1586
        self, info: StrawberryInfo, first_id: str, second_id: str, id: str
    ) -> MutationResult:
        """One junction-backed relationship between the other ends of two relationships that share
        a middle table, named ``id``; the two stay."""
        from provisa.api.admin import join_through
        from provisa.core.relationship_naming import RelationshipNameTaken

        require_capability(info, "create_relationship")
        pool = await _get_pool()
        async with pool.acquire() as _conn:
            conn = cast("Connection", _conn)
            planned = await join_through.plan(conn, first_id, second_id)
            if planned is None:
                return MutationResult(
                    success=False,
                    message=(
                        f"Relationships {first_id!r} and {second_id!r} share no middle table, "
                        "or their other ends are joined through it already"
                    ),
                    code="relationship.join_through_none",
                    params={"first": first_id, "second": second_id},
                )
            try:
                result, _ = await join_through.create(info, conn, planned.through, id)
            except RelationshipNameTaken as taken:
                return MutationResult(
                    success=False, message=str(taken), code=taken.code, params=taken.params
                )
        return result

    @strawberry.mutation
    async def create_code_resolver(  # REQ-2249
        self, info: StrawberryInfo, input: CodeResolverInput
    ) -> MutationResult:
        """A code resolver set: its bridge view and its relationships, saved as one. Each object
        is saved by its own kind's mutation, which asks its own rights too."""
        require_capability(info, "create_relationship")
        from provisa.api.admin import code_resolver

        return await code_resolver.save(info, input, creating=True)

    @strawberry.mutation
    async def update_code_resolver(  # REQ-2249
        self, info: StrawberryInfo, input: CodeResolverInput
    ) -> MutationResult:
        """A change to a code resolver set, made to its objects together."""
        require_capability(info, "create_relationship")
        from provisa.api.admin import code_resolver

        return await code_resolver.save(info, input, creating=False)

    @strawberry.mutation
    async def retire_code_resolver(  # REQ-2249, REQ-2248
        self, info: StrawberryInfo, id: str, reason: str | None = None
    ) -> MutationResult:
        """Retire a code resolver set: its bridge view and its relationships, together."""
        require_capability(info, "create_relationship")
        require_capability(info, "table_registration")
        from provisa.api.admin import code_resolver

        return await code_resolver.retire(info, id, reason)

    @strawberry.mutation
    async def delete_relationship(
        self,
        info: StrawberryInfo,
        id: str,
        # REQ-2145: as on a save -- each tag a re-homed key ref loses, confirmed or carried.
        confirm_tag_loss: list[str] | None = None,
        carry_tags: bool = False,
    ) -> MutationResult:
        require_capability(info, "create_relationship")
        from provisa.api.admin.domain_guard import relationship_domains, require_domains
        from provisa.core.repositories import relationship as rel_repo
        from provisa.core.term_tags import (
            TagLossRefused,
            TermTagRefused,
            inherited_snapshot,
            tag_changes_of_moves,
        )

        pool = await _get_pool()
        from provisa.api.admin.read_rights import reader_for, relationship_readable

        # REQ-2152: a relationship joining a column the caller is not served is answered as
        # missing.
        async with pool.acquire() as conn:
            _readable = await relationship_readable(cast("Connection", conn), reader_for(info), id)
        if not _readable:
            return MutationResult(
                success=False,
                message=f"Relationship {id!r} not found",
                code="schema.relationship_not_found",
                params={"relationship": id},
            )
        async with pool.acquire() as conn:
            # REQ-1531: a relationship belongs to the domains of both tables it joins.
            domains = await relationship_domains(cast("Connection", conn), id)
            if domains is not None:
                require_domains(info, domains)
            _conn = cast("Connection", conn)
            from provisa.api.admin.code_resolver import held_by_set

            _held = held_by_set(await rel_repo.get(_conn, id), "relationship", id)  # REQ-2249
            if _held is not None:
                return _held
            try:
                async with _conn.transaction():
                    compiled = await MetricCheck.begin(_conn)  # REQ-2438
                    tags_before = await inherited_snapshot(_conn)
                    deleted = await rel_repo.delete(_conn, id)
                    await compiled.require(_conn)
                    await tag_changes_of_moves(
                        _conn,
                        tags_before,
                        confirm_tag_loss=confirm_tag_loss or (),
                        carry_tags=carry_tags,
                    )
            except (TagLossRefused, TermTagRefused) as refused:
                return _tag_move_refusal(refused)
            except MetricNotCompiled as refused:  # REQ-2438: a metric joins over it
                return await metric_refusal(info, _conn, refused)
            except rel_repo.RelationshipDeleteRefused as refused:
                from provisa.api.admin.read_rights import reader_for, refusal

                # REQ-2152: only the dependents the caller may read, never how many.
                _said, _named = await refusal(_conn, reader_for(info), refused)
                # REQ-1918: a published view relies on it; nothing is removed, each is named.
                return MutationResult(
                    success=False,
                    message=_said,
                    code="schema.relationship_has_dependents",
                    params={
                        "relationship": id,
                        "dependents": _named,
                    },
                )
        if deleted:
            await _rebuild_schemas()
            return MutationResult(
                success=True,
                message=f"Relationship {id!r} deleted",
                code="schema.relationship_deleted",
                params={"relationship": id},
            )
        return MutationResult(
            success=False,
            message=f"Relationship {id!r} not found",
            code="schema.relationship_not_found",
            params={"relationship": id},
        )

    # ── Admin: Cache Configuration ──

    @strawberry.mutation
    async def update_source_cache(
        self,
        info: StrawberryInfo,
        source_id: str,
        cache_enabled: bool,
        cache_ttl: int | None = None,
    ) -> MutationResult:
        """Update cache settings for a source."""
        require_capability(info, "source_registration")
        from provisa.core.cache_ttl import cache_ttl_refusal  # REQ-2031

        _ttl_err = cache_ttl_refusal(cache_ttl)
        if _ttl_err is not None:
            return MutationResult(
                success=False,
                message=_ttl_err,
                code="schema.invalid_cache_ttl",
                params={"source": source_id},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            from provisa.api.admin._connector_values import fixed_refusal_by_id

            _fixed = await fixed_refusal_by_id(  # REQ-2221
                conn, source_id, {"cache_enabled": cache_enabled, "cache_ttl": cache_ttl}
            )
            if _fixed is not None:
                return _fixed
            _sig = await conn.execute_core(
                select(
                    sources.c.change_signal,
                    sources.c.replicate,
                    sources.c.load_protected,
                    sources.c.freshness_gate,
                ).where(sources.c.id == source_id)
            )
            _sig_row = _sig.fetchone()
            if _sig_row is not None:
                _ttl_refusal = await landing_ttl_refusal(  # REQ-1907
                    conn,
                    source_id,
                    source=SourceTtl(
                        _sig_row.change_signal,
                        cache_ttl,
                        _sig_row.replicate,
                        _sig_row.load_protected,
                        _sig_row.freshness_gate,
                    ),
                )
                if _ttl_refusal is not None:
                    return _ttl_refusal
            changed = await source_repo.update_values(
                conn, source_id, {"cache_enabled": cache_enabled, "cache_ttl": cache_ttl}
            )
            if changed == 0:
                return MutationResult(
                    success=False,
                    message=f"Source {source_id!r} not found",
                    code="schema.source_not_found",
                    params={"source": source_id},
                )
        from provisa.dq.scan import reschedule_org_checkers

        await reschedule_org_checkers()  # REQ-2158: a member's type check runs on its new interval
        return MutationResult(
            success=True,
            message=f"Cache settings updated for source {source_id!r}",
            code="schema.source_cache_updated",
            params={"source": source_id},
        )

    @strawberry.mutation
    async def update_table_cache(
        self, info: StrawberryInfo, table_id: int, cache_ttl: int | None = None
    ) -> MutationResult:
        """Update cache TTL for a registered table."""
        require_capability(info, "table_registration")
        _unread = await _table_unread(info, table_id)  # REQ-2152
        if _unread is not None:
            return _unread
        from provisa.core.cache_ttl import cache_ttl_refusal  # REQ-2031

        _ttl_err = cache_ttl_refusal(cache_ttl)
        if _ttl_err is not None:
            return MutationResult(
                success=False,
                message=_ttl_err,
                code="schema.invalid_cache_ttl",
                params={"table": str(table_id)},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _t = await conn.execute_core(
                select(
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                    registered_tables.c.change_signal,
                    registered_tables.c.materialize,
                    registered_tables.c.row_materialize,
                    registered_tables.c.replicate,
                    registered_tables.c.load_protected,
                    registered_tables.c.freshness_gate,
                ).where(registered_tables.c.id == table_id)
            )
            _t_row = _t.fetchone()
            if _t_row is not None:
                _ttl_refusal = await landing_ttl_refusal(  # REQ-1907
                    conn,
                    _t_row.source_id,
                    table=TableTtl(
                        _t_row.schema_name,
                        _t_row.table_name,
                        _t_row.change_signal,
                        cache_ttl,
                        _t_row.materialize,
                        _t_row.row_materialize,
                        _t_row.replicate,
                        _t_row.load_protected,
                        _t_row.freshness_gate,
                    ),
                )
                if _ttl_refusal is not None:
                    return _ttl_refusal
                from types import SimpleNamespace

                from provisa.api.app import state as _ttl_state
                from provisa.dq.registration import is_checker_source_type, require_scan_interval

                if is_checker_source_type(_ttl_state.source_types.get(_t_row.source_id)):
                    try:  # REQ-1443: a checker table's cache_ttl is the interval it scans on
                        require_scan_interval(
                            SimpleNamespace(table_name=_t_row.table_name, cache_ttl=cache_ttl)
                        )
                    except ValueError as _interval_err:
                        return MutationResult(
                            success=False,
                            message=str(_interval_err),
                            code="dq.scan_interval_required",
                            params={"table": _t_row.table_name},
                        )
            changed = await table_repo.update_values(conn, table_id, {"cache_ttl": cache_ttl})
            if changed == 0:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_not_found",
                    params={"table": table_id},
                )
        from provisa.dq.scan import reschedule_org_checkers

        await reschedule_org_checkers()  # REQ-1443: a checker table scans on its new interval
        return MutationResult(
            success=True,
            message=f"Cache TTL updated for table {table_id}",
            code="schema.table_cache_updated",
            params={"table": table_id},
        )

    @strawberry.mutation
    async def update_table_role_ttl(
        self, info: StrawberryInfo, table_id: int, role_ttl: list[RoleTtlInput]
    ) -> MutationResult:  # REQ-1907
        """Full-replace a table's role -> TTL list. Every role must exist, appear once, and carry a
        non-negative TTL; any violation rejects the whole list."""
        require_capability(info, "table_registration")
        _unread = await _table_unread(info, table_id)  # REQ-2152
        if _unread is not None:
            return _unread
        pool = await _get_pool()
        async with pool.acquire() as conn:
            refusal = await role_ttl_refusal(conn, role_ttl)
            if refusal is not None:
                return refusal
            changed = await table_repo.update_values(
                conn, table_id, {"role_ttl": {e.role: e.ttl for e in role_ttl}}
            )
            if changed == 0:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_not_found",
                    params={"table": table_id},
                )
        return MutationResult(
            success=True,
            message=f"Role TTLs updated for table {table_id}",
            code="schema.table_role_ttl_updated",
            params={"table": table_id},
        )

    @strawberry.mutation
    async def update_table_paging(
        self, info: StrawberryInfo, table_id: int, paging: PagingInput | None = None
    ) -> MutationResult:  # REQ-318
        """Replace a table's paging (null clears it): a paged REST endpoint's type and parameters,
        or a connection table's max_rows, which may only lower graphql_remote.max_rows."""
        from provisa.api.admin._table_paging import save_table_paging
        from provisa.api.app import state

        require_capability(info, "table_registration")

        _unread = await _table_unread(info, table_id)  # REQ-2152

        if _unread is not None:
            return _unread
        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await save_table_paging(state, conn, table_id, paging)

    @strawberry.mutation
    async def update_source_replicate(
        self, info: StrawberryInfo, source_id: str, replicate: int | None = None
    ) -> MutationResult:  # REQ-826
        """Set when a source's tables are served from their replicas — the default a table with
        no value of its own inherits. None = Default (the global threshold), -1 = never, N > 0 =
        once a table passes N governed statements per interval, 0 = always."""
        require_capability(info, "source_registration")
        invalid = _invalid_replicate(replicate)
        if invalid is not None:
            return invalid
        pool = await _get_pool()
        async with pool.acquire() as conn:
            from provisa.api.admin._connector_values import fixed_refusal_by_id

            _fixed = await fixed_refusal_by_id(  # REQ-2221
                conn, source_id, {"replicate": replicate}
            )
            if _fixed is not None:
                return _fixed
            _row = await conn.execute_core(
                select(
                    sources.c.change_signal,
                    sources.c.cache_ttl,
                    sources.c.load_protected,
                    sources.c.freshness_gate,
                ).where(sources.c.id == source_id)
            )
            row = _row.fetchone()
            if row is None:
                return MutationResult(
                    success=False,
                    message=f"Source {source_id!r} not found",
                    code="schema.source_not_found",
                    params={"source": source_id},
                )
            # REQ-826 / REQ-1907: judged with the value being saved — load_protected with never
            # is contradictory, and a table this now says is replicated needs its refresh clock.
            # A save that passed and then failed every read is refused here instead.
            _refusal = await landing_ttl_refusal(
                conn,
                source_id,
                source=SourceTtl(
                    row.change_signal,
                    row.cache_ttl,
                    replicate,
                    row.load_protected,
                    row.freshness_gate,
                ),
            )
            if _refusal is not None:
                return _refusal
            await source_repo.update_values(conn, source_id, {"replicate": replicate})
        # The operator floor routing reads (REQ-030) is keyed on the schema generation; bump it so
        # the next read routes under the new setting instead of a cached decision.
        await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"replicate set for source {source_id!r}",
            code="schema.source_replicate_set",
            params={"source": source_id},
        )

    @strawberry.mutation
    async def update_table_replicate(
        self, info: StrawberryInfo, table_id: int, replicate: int | None = None
    ) -> MutationResult:  # REQ-826
        """Set when one table is served from its replica; None = inherit its source's value.
        -1 = never, N > 0 = once it passes N governed statements per interval, 0 = always."""
        require_capability(info, "table_registration")
        _unread = await _table_unread(info, table_id)  # REQ-2152
        if _unread is not None:
            return _unread
        invalid = _invalid_replicate(replicate)
        if invalid is not None:
            return invalid
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _row = await conn.execute_core(
                select(
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                    registered_tables.c.change_signal,
                    registered_tables.c.cache_ttl,
                    registered_tables.c.materialize,
                    registered_tables.c.row_materialize,
                    registered_tables.c.load_protected,
                    registered_tables.c.freshness_gate,
                ).where(registered_tables.c.id == table_id)
            )
            row = _row.fetchone()
            if row is None:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_not_found",
                    params={"table": table_id},
                )
            # REQ-826 / REQ-1907: judged with the value being saved (see update_source_replicate).
            _refusal = await landing_ttl_refusal(
                conn,
                row.source_id,
                table=TableTtl(
                    row.schema_name,
                    row.table_name,
                    row.change_signal,
                    row.cache_ttl,
                    row.materialize,
                    row.row_materialize,
                    replicate,
                    row.load_protected,
                    row.freshness_gate,
                ),
            )
            if _refusal is not None:
                return _refusal
            await table_repo.update_values(conn, table_id, {"replicate": replicate})
        # A saved value must route: the floored tables and the replica routes are published by
        # the schema build.
        await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"replicate set for table {table_id}",
            code="schema.table_replicate_set",
            params={"table": table_id},
        )

    @strawberry.mutation
    async def set_table_region(
        self, info: StrawberryInfo, table_id: int, region: str | None = None
    ) -> MutationResult:  # REQ-1921
        """Set where one table's data lives (None = no region): the one place a registered
        table's region changes. Its copies follow — built in the new region, retired elsewhere."""
        return await _set_table_region(info, table_id, region)

    @strawberry.mutation
    async def withdraw_table(self, info: StrawberryInfo, table_id: int) -> MutationResult:
        """Take a table or view out of production (REQ-1921): it serves no role on any front
        door, no engine reads it and its replica is removed; its definition, grants and
        relationships stay, and its domain's stewards may preview it. ``putBackTable`` returns it."""
        return await _set_table_withdrawn(info, table_id, True, None)

    @strawberry.mutation
    async def put_back_table(
        self, info: StrawberryInfo, table_id: int, region: str | None = strawberry.UNSET
    ) -> MutationResult:
        """Return a withdrawn table or view to production (REQ-1921) in ``region`` (null: no
        region), within the regions the caller's data_residency grant covers: the second step of
        a move between regions."""
        if region is strawberry.UNSET:
            return _put_back_needs_region(f"table {table_id}")
        return await _set_table_withdrawn(info, table_id, False, region)

    @strawberry.mutation
    async def withdraw_source(self, info: StrawberryInfo, source_id: str) -> MutationResult:
        """Take a source out of production (REQ-1921): none of its tables serves any role, no
        engine attaches it and none of its tables keeps a replica; its definition, tables and
        grants stay. ``putBackSource`` returns it."""
        return await _set_source_withdrawn(info, source_id, True, None)

    @strawberry.mutation
    async def put_back_source(
        self, info: StrawberryInfo, source_id: str, region: str | None = strawberry.UNSET
    ) -> MutationResult:
        """Return a withdrawn source to production (REQ-1921) in ``region`` (null: no region),
        within the regions the caller's data_residency grant covers."""
        if region is strawberry.UNSET:
            return _put_back_needs_region(f"source {source_id}")
        return await _set_source_withdrawn(info, source_id, False, region)

    @strawberry.mutation
    async def set_source_setup_outcomes(
        self,
        info: StrawberryInfo,
        source_id: str,
        tables: SetupTablesOutcome | None = None,
        relationships: SetupRelationshipsOutcome | None = None,
        query: SetupQueryOutcome | None = None,
    ) -> MutationResult:  # REQ-2262
        """Record what became of each step of a source's setup, replacing what was held: one
        record per source, shared by every user and environment. A step left null is open; all
        null is Run setup again. Needs source_registration."""
        from provisa.core.models import BUILT_IN_SOURCE_IDS, SourceSetupOutcomes
        from provisa.core.repositories import source as source_repo

        require_capability(info, "source_registration")
        if source_id in BUILT_IN_SOURCE_IDS:
            return _source_not_found(source_id)
        outcomes = SourceSetupOutcomes(
            tables=tables.value if tables else None,
            relationships=relationships.value if relationships else None,
            query=query.value if query else None,
        )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            stored = await source_repo.set_setup_outcomes(conn, source_id, outcomes)
        if stored is None:
            return _source_not_found(source_id)
        return MutationResult(
            success=True,
            message=f"source {source_id!r} setup recorded",
            code="schema.source_setup_recorded",
            params={"source": source_id},
        )

    @strawberry.mutation
    async def set_source_region(
        self, info: StrawberryInfo, source_id: str, region: str | None = None
    ) -> MutationResult:  # REQ-1921
        """Set the region the admin form starts this source's new tables in (None = the
        connected one). Moves no existing table."""
        require_capability(info, "source_registration")
        from provisa.core.repositories import region as region_repo

        pool = await _get_pool()
        async with pool.acquire() as conn:
            stored = (
                await conn.execute_core(select(sources.c.region).where(sources.c.id == source_id))
            ).fetchone()
            if stored is not None:
                refused_here = _residency_refusal(
                    info, f"source {source_id}", stored.region, region
                )
                if refused_here is not None:
                    return refused_here
            try:
                await region_repo.set_source_region(conn, source_id, region)
            except LookupError:
                return MutationResult(
                    success=False,
                    message=f"Source {source_id!r} not found",
                    code="schema.source_not_found",
                    params={"source": source_id},
                )
            except ValueError as refused:
                return MutationResult(
                    success=False,
                    message=str(refused),
                    code="schema.region_refused",
                    params={"source": source_id, "region": region, "reason": str(refused)},
                )
        return MutationResult(
            success=True,
            message=f"region of source {source_id!r} set to {region or 'none'}",
            code="schema.source_region_set",
            params={"source": source_id, "region": region},
        )

    @strawberry.mutation
    async def update_source_load_protection(
        self,
        info: StrawberryInfo,
        source_id: str,
        load_protected: bool,
        off_peak_window: str | None = None,
        off_peak_tz: str = "UTC",
    ) -> MutationResult:  # REQ-1141
        """Mark a source load-protected (scheduled-refresh-only) and set its off-peak window.

        Enforces the REQ-1141 rule that a load-protected source MUST arm at least one refresh gate
        (off-peak window, a cache_ttl cadence, or a probing change_signal); a validation failure is a
        governed error, never a silently-accepted no-gate config."""
        require_capability(info, "source_registration")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            from provisa.api.admin._connector_values import fixed_refusal_by_id

            _fixed = await fixed_refusal_by_id(  # REQ-2221
                conn,
                source_id,
                {
                    "load_protected": load_protected,
                    "off_peak_window": off_peak_window,
                    "off_peak_tz": off_peak_tz,
                },
            )
            if _fixed is not None:
                return _fixed
            _res = await conn.execute_core(
                select(
                    sources.c.cache_ttl,
                    sources.c.change_signal,
                    sources.c.replicate,
                    sources.c.freshness_gate,
                ).where(sources.c.id == source_id)
            )
            row = _res.fetchone()
            if row is None:
                return MutationResult(
                    success=False,
                    message=f"Source {source_id!r} not found",
                    code="schema.source_not_found",
                    params={"source": source_id},
                )
            err = _validate_load_protection(
                load_protected, off_peak_window, row.cache_ttl, row.change_signal, source_id
            )
            if err is not None:
                return err
            _window = _parsed_off_peak(off_peak_window, off_peak_tz)
            if isinstance(_window, MutationResult):
                return _window
            # REQ-826: load_protected contradicts replicate -1 (never), on the source or on a
            # table of it that inherits the value being saved.
            _contradicted = await replicate_contradiction_refusal(
                conn,
                source_id,
                source=SourceTtl(
                    row.change_signal,
                    row.cache_ttl,
                    row.replicate,
                    load_protected,
                    row.freshness_gate,
                ),
            )
            if _contradicted is not None:
                return _contradicted
            await source_repo.update_values(
                conn,
                source_id,
                {
                    "load_protected": load_protected,
                    "off_peak_window": off_peak_window,
                    "off_peak_tz": off_peak_tz,
                },
            )
        # The operator floor routing reads (REQ-030) is keyed on the schema generation; bump it so
        # the next read routes under the new setting instead of a cached decision. A save of
        # the setting the source already has changes no routing and builds nothing (REQ-1914).
        await _rebuild_schemas(if_stale=True)
        return MutationResult(
            success=True,
            message=f"load protection set for source {source_id!r}",
            code="schema.source_load_protection_set",
            params={"source": source_id},
        )

    @strawberry.mutation
    async def update_table_load_protection(
        self,
        info: StrawberryInfo,
        table_id: int,
        load_protected: bool | None = None,
        off_peak_window: str | None = None,
        off_peak_tz: str | None = None,
    ) -> MutationResult:  # REQ-1141
        """Override load protection for one table; None load_protected = inherit the source default.

        When the EFFECTIVE load_protected is True, enforces the REQ-1141 ≥1-gate rule over the
        effective (table→source) window/cadence/probe."""
        require_capability(info, "table_registration")
        _unread = await _table_unread(info, table_id)  # REQ-2152
        if _unread is not None:
            return _unread
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _res = await conn.execute_core(
                select(
                    registered_tables.c.source_id,
                    registered_tables.c.cache_ttl,
                    registered_tables.c.change_signal,
                    registered_tables.c.off_peak_window,
                    registered_tables.c.business_key,
                    registered_tables.c.replicate,
                ).where(registered_tables.c.id == table_id)
            )
            row = _res.fetchone()
            if row is None:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_not_found",
                    params={"table": table_id},
                )
            # REQ-1141/1162: load protection (WHEN a source may be hit) and snapshotting (WHAT
            # point-in-time the data represents) are different axes, but on ONE table their timing can
            # fight — a snapshot boundary can fall outside the off-peak window, so the snapshot never
            # captures the intended instant. Warn (not block): they compose only when the snapshot
            # deadline can wait for the off-peak refresh (allowed_lateness).
            if _snapshot_load_protection_conflict(
                load_protected, off_peak_window, row.business_key
            ):
                logging.getLogger(__name__).warning(
                    "table %s: load protection (off-peak window) AND history keyed on %r are both set — "
                    "verify the snapshot boundary falls inside the off-peak refresh window (or that "
                    "allowed_lateness covers the lag), else snapshots may miss their intended instant "
                    "(REQ-1141/1162)",
                    table_id,
                    row.business_key,
                )
            _sres = await conn.execute_core(
                select(
                    sources.c.load_protected,
                    sources.c.cache_ttl,
                    sources.c.change_signal,
                    sources.c.off_peak_window,
                    sources.c.replicate,
                ).where(sources.c.id == row.source_id)
            )
            src = _sres.fetchone()
            effective_lp = src.load_protected if load_protected is None else load_protected
            eff_window = off_peak_window or (src.off_peak_window if src else None)
            eff_ttl = (
                row.cache_ttl if row.cache_ttl is not None else (src.cache_ttl if src else None)
            )
            eff_sig = row.change_signal or (src.change_signal if src else None)
            err = _validate_load_protection(
                effective_lp, eff_window, eff_ttl, eff_sig, f"table {table_id}"
            )
            if err is not None:
                return err
            _window = _parsed_off_peak(off_peak_window, off_peak_tz or "UTC")
            if isinstance(_window, MutationResult):
                return _window
            # REQ-826: load_protected contradicts a resolved replicate of -1 (never).
            from provisa.core.replicate import contradiction

            _contradicted = contradiction(
                row.replicate if row.replicate is not None else src.replicate, bool(effective_lp)
            )
            if _contradicted is not None:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id}: {_contradicted}",
                    code="schema.replicate_contradicts_load_protected",
                    params={"table": str(table_id)},
                )
            await table_repo.update_values(
                conn,
                table_id,
                {
                    "load_protected": load_protected,
                    "off_peak_window": off_peak_window,
                    "off_peak_tz": off_peak_tz,
                },
            )
        # A saved value must route: the floored tables and the replica routes are published by
        # the schema build.
        await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"load protection set for table {table_id}",
            code="schema.table_load_protection_set",
            params={"table": table_id},
        )

    # ── Admin: Naming Convention ──

    @strawberry.mutation
    async def update_gql_naming_convention(
        self, info: StrawberryInfo, convention: str
    ) -> MutationResult:  # REQ-253, REQ-416
        """Set the acting org's GraphQL naming convention (REQ-1327) and rebuild its schemas."""
        require_capability(info, "table_registration")
        from provisa.api.app import state

        from provisa.compiler import naming as _naming

        # REQ-416: reject free-form conventions; only the presets (and their aliases) are valid.
        err = _naming.validation_error_for_convention(convention)
        if err:
            return MutationResult(success=False, message=err)

        convention = _naming.normalize_convention(convention)  # REQ-195: kept as its preset
        from provisa.core.org_settings import read_org_overrides, write_org_overrides

        assert state.model_db is not None, "an org's convention is stored in its model"
        overrides = await read_org_overrides(state.model_db)
        await write_org_overrides(
            state.model_db,
            {"naming": {**(overrides.get("naming") or {}), "convention": convention}},
            updated_by=getattr(
                getattr(info.context["request"].state, "identity", None), "user_id", "anonymous"
            ),
        )
        state.settings_overrides = await read_org_overrides(state.model_db)
        await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"Naming convention set to {convention!r}",
            code="schema.naming_convention_set",
            params={"convention": convention},
        )

    @strawberry.mutation
    async def update_source_naming(
        self, info: StrawberryInfo, source_id: str, gql_naming_convention: Optional[str] = None
    ) -> MutationResult:
        """Update naming convention for a source."""
        require_capability(info, "source_registration")
        refusal = naming_refusal(gql_naming_convention)
        if refusal is not None:
            return refusal
        from provisa.compiler.naming import stored_convention

        pool = await _get_pool()
        async with pool.acquire() as conn:
            changed = await source_repo.update_values(
                conn, source_id, {"gql_naming_convention": stored_convention(gql_naming_convention)}
            )
            if changed == 0:
                return MutationResult(
                    success=False,
                    message=f"Source {source_id!r} not found",
                    code="schema.source_not_found",
                    params={"source": source_id},
                )
        await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"Naming convention updated for source {source_id!r}",
            code="schema.source_naming_updated",
            params={"source": source_id},
        )

    @strawberry.mutation
    async def update_source_allowed_domains(
        self,
        info: StrawberryInfo,
        source_id: str,
        allowed_domains: list[str],
        approval_hook: bool | None = None,
    ) -> MutationResult:  # REQ-1531, REQ-204
        """Set the allowed domain list for a source (empty list = unrestricted) and, when given,
        whether the approval hook is asked for its every table: a source saved by a register route
        of its own has both saved here, in one schema rebuild."""
        # REQ-1531: this decides which domains may reach a source at all. It belongs to whoever
        # registers sources, and opening the source to a domain — or, with an empty list, to
        # every domain — needs the caller to reach that domain. Closing it to one needs no reach.
        from provisa.api.admin.capabilities import (
            require_capability,
            require_reach_of_added_domains,
        )
        from provisa.core.repositories import source as source_repo

        require_capability(info, "source_registration")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            held = await source_repo.get(cast("Connection", conn), source_id)
            if held is not None:
                require_reach_of_added_domains(
                    info, held["allowed_domains"] or [], allowed_domains, empty_is_all=True
                )
            _governance: dict[str, Any] = {"allowed_domains": allowed_domains}
            if approval_hook is not None:
                _governance["approval_hook"] = approval_hook  # REQ-204
            changed = await source_repo.update_values(conn, source_id, _governance)
            if changed == 0:
                return MutationResult(
                    success=False,
                    message=f"Source {source_id!r} not found",
                    code="schema.source_not_found",
                    params={"source": source_id},
                )
        from provisa.api.app import state

        if allowed_domains:
            state.source_allowed_domains[source_id] = list(allowed_domains)
        else:
            state.source_allowed_domains.pop(source_id, None)
        # REQ-1914: a register route's source form sends the domains the source was just stored
        # and built with; a save that changed nothing the build reads builds nothing.
        await _rebuild_schemas(if_stale=True)
        return MutationResult(
            success=True,
            message=f"Allowed domains updated for source {source_id!r}",
            code="schema.allowed_domains_updated",
            params={"source": source_id},
        )

    @strawberry.mutation
    async def update_table_naming(
        self, info: StrawberryInfo, table_id: int, gql_naming_convention: Optional[str] = None
    ) -> MutationResult:
        """Update naming convention for a registered table."""
        require_capability(info, "table_registration")
        _unread = await _table_unread(info, table_id)  # REQ-2152
        if _unread is not None:
            return _unread
        refusal = naming_refusal(gql_naming_convention)
        if refusal is not None:
            return refusal
        pool = await _get_pool()
        async with pool.acquire() as conn:
            if await save_naming(cast("Connection", conn), table_id, gql_naming_convention) == 0:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_not_found",
                    params={"table": table_id},
                )
        await _rebuild_schemas()
        return MutationResult(
            success=True,
            message=f"Naming convention updated for table {table_id}",
            code="schema.table_naming_updated",
            params={"table": table_id},
        )

    # ── Admin: Forced Regen ──

    @strawberry.mutation
    async def force_regen(
        self, info: StrawberryInfo, table_id: int, reason: str
    ) -> MutationResult:  # REQ-968
        """Recompute one table's landed rows ON DEMAND, bypassing the REQ-958/981 change gate.

        THE SCOPE IS DERIVED, never asked of the operator: a derived view recomputes from its own SQL
        (``node``) while a landed source re-lands and cascades to its dependents (``source``) — the
        operator knows they want this table rebuilt, not which kind of node the event loop thinks it
        is. A table that federates LIVE has no landed rows to regenerate, so it is refused rather than
        given an event nothing will ever claim. The reason is REQ-968's audit why-tag and rides on the
        posted event.
        """
        require_capability(info, "org_settings")
        from provisa.api.app import state
        from provisa.api.admin._refresh_summary import _resolve_engine
        from provisa.events import injector
        from provisa.federation.engine import UnreachableSource
        from provisa.federation.strategy import Strategy, federate

        pool = await _get_pool()
        async with pool.acquire() as conn:
            row = (
                await conn.execute_core(
                    select(
                        registered_tables.c.schema_name,
                        registered_tables.c.table_name,
                        registered_tables.c.source_id,
                    ).where(registered_tables.c.id == table_id)
                )
            ).fetchone()
            if row is None:
                return MutationResult(
                    success=False,
                    message=f"Table {table_id} not found",
                    code="schema.table_not_found",
                    params={"table": table_id},
                )
            schema_name, table_name, source_id = row[0], row[1], row[2]
            from provisa.events.nodes import source_node, view_node

            view = state.mv_registry.get(view_build_id(schema_name, table_name))
            node = (
                view_node(view)
                if view is not None
                else source_node(source_id, schema_name, table_name)
            )
            if view is not None:
                scope = "node"  # a derived view: recompute its SQL without re-landing its inputs
            else:
                scope = "source"
                engine = _resolve_engine()
                if engine is None:
                    return MutationResult(
                        success=False,
                        message="Federation engine is not ready",
                        code="schema.engine_not_ready",
                        params={"table": node},
                    )
                # The live config's own Source model — the same object the event loop classifies from,
                # so this answer and the DAG's cannot disagree.
                src = next(
                    (
                        s
                        for s in (state.config.sources if state.config else [])
                        if s.id == source_id
                    ),
                    None,
                )
                if src is None:
                    return MutationResult(
                        success=False,
                        message=f"Source {source_id!r} not found",
                        code="schema.source_not_found",
                        params={"source": source_id},
                    )
                try:
                    landed = federate(src, engine) is Strategy.MATERIALIZED
                except UnreachableSource:
                    # The source is down. Its replica is a frozen snapshot (REQ-1143), and a forced
                    # re-land is exactly how an operator retries the load once it is back.
                    landed = True
                if not landed:
                    return MutationResult(
                        success=False,
                        message=f"{node} federates live — it has no landed rows to regenerate",
                        code="schema.table_not_landed",
                        params={"table": node},
                    )
            try:
                event_id = await injector.force_regen(conn, scope=scope, node=node, reason=reason)
            except ValueError as exc:  # REQ-968 refuses a missing reason / unknown scope, loudly
                return MutationResult(
                    success=False,
                    message=str(exc),
                    code="schema.regen_refused",
                    params={"table": node},
                )
        return MutationResult(
            success=True,
            message=f"Regen queued for {node}",
            code="schema.regen_queued",
            params={"table": node, "scope": scope, "event": event_id},
        )

    # ── Admin: MV Management ──

    @strawberry.mutation
    async def refresh_mv(
        self,
        info: StrawberryInfo,
        mv_id: str,
        full: bool = False,
        window: Optional[date] = None,
    ) -> MutationResult:  # REQ-133, REQ-158, REQ-2109, REQ-2120
        """Trigger a manual refresh of a materialized view. ``full`` rebuilds every valid date of
        a view inheriting its versions, ignoring its watermark (REQ-2109). ``window`` builds the
        view sealed at that business day's close, by the calendar it names (REQ-2120)."""
        from provisa.api.admin.materialize_right import MAY_REFRESH, refresh_refusal
        from provisa.api.app import state
        from provisa.api.data_change_commands import refresh_view

        # REQ-2516: its author's to refresh, in the view's own domain
        require_right_in_domains(info, MAY_REFRESH, ())
        refusal = await refresh_refusal(_writer_identity(info), state, mv_id)
        if refusal is not None:
            raise PermissionError(refusal)

        # REQ-1008: the one refresh, which provisa.refresh_mv runs too.
        return MutationResult(**await refresh_view(state, mv_id, full=full, window=window))

    @strawberry.mutation
    async def toggle_mv(self, info: StrawberryInfo, mv_id: str, enabled: bool) -> MutationResult:
        """Enable or disable a materialized view."""
        require_capability(info, "table_registration")
        from provisa.api.app import state
        from provisa.mv.models import MVStatus

        mv = state.mv_registry.get(mv_id)
        if mv is None:
            return MutationResult(
                success=False,
                message=f"MV {mv_id!r} not found",
                code="schema.mv_not_found",
                params={"mv": mv_id},
            )
        mv.enabled = enabled
        if not enabled:
            mv.status = MVStatus.DISABLED
        elif mv.status == MVStatus.DISABLED:
            mv.status = MVStatus.STALE
        return MutationResult(
            success=True,
            message=f"MV {mv_id!r} {'enabled' if enabled else 'disabled'}",
            code="schema.mv_enabled" if enabled else "schema.mv_disabled",
            params={"mv": mv_id},
        )

    @strawberry.mutation
    async def update_version_log(
        self, info: StrawberryInfo, mv_id: str, refresh_interval: int, allowed_lateness: float
    ) -> MutationResult:  # REQ-2109
        """Set how often a table's version log is captured and how late a row it reads may be
        committed: kept on the table's own row, which the log is built from at every rebuild."""
        require_capability(info, "table_registration")
        from provisa.api.app import state
        from provisa.mv.bitemporal_capture import logged_table_id

        mv = state.mv_registry.get(mv_id)
        table_id = logged_table_id(mv_id)
        if mv is None or table_id is None:
            return MutationResult(
                success=False,
                message=f"No version log {mv_id!r}",
                code="schema.mv_not_found",
                params={"mv": mv_id},
            )
        pool = await _get_pool()
        async with pool.acquire() as conn:
            await table_repo.update_values(
                conn,
                table_id,
                {"mv_refresh_interval": refresh_interval, "mv_allowed_lateness": allowed_lateness},
            )
        mv.refresh_interval = refresh_interval
        mv.allowed_lateness = allowed_lateness
        return MutationResult(
            success=True,
            message=f"Version log {mv_id!r} updated",
            code="schema.version_log_updated",
            params={"mv": mv_id},
        )

    # ── Admin: Cache Management ──

    @strawberry.mutation
    async def purge_cache(self, info: StrawberryInfo) -> MutationResult:
        """Purge the cached query results of the org and environment the caller is acting in."""
        require_capability(info, "org_settings")
        from provisa.api.app import state
        from provisa.cache import tenancy

        try:
            # REQ-595: an org administrator's purge reaches that org's entries, never another's.
            count = await tenancy.purge_acting_place(state)
            return MutationResult(
                success=True,
                message=f"Purged {count} cache entries",
                code="schema.cache_purged",
                params={"count": count},
            )
        except Exception as e:
            logging.getLogger(__name__).exception("purge_cache failed")
            return MutationResult(success=False, message=str(e))

    @strawberry.mutation
    async def purge_cache_by_table(self, info: StrawberryInfo, table_id: int) -> MutationResult:
        """Purge cached results for a specific table."""
        require_capability(info, "org_settings")
        from provisa.api.app import state

        try:
            from provisa.cache.tenancy import invalidate_tables

            # REQ-595: the acting org's entries — the tenant they were written under.
            count = await invalidate_tables(state, [table_id])
            return MutationResult(
                success=True,
                message=f"Purged {count} cache entries for table {table_id}",
                code="schema.cache_purged_table",
                params={"count": count, "table": table_id},
            )
        except Exception as e:
            logging.getLogger(__name__).exception("purge_cache_by_table %s failed", table_id)
            return MutationResult(success=False, message=str(e))

    @strawberry.mutation
    async def invalidate_file_source(self, info: StrawberryInfo, table_id: int) -> MutationResult:
        """Force a sqlite file-connector table's next access to re-sync from disk."""
        require_capability(info, "source_registration")
        return await _ops.invalidate_file_source(table_id)

    # ── Admin: Scheduled Task Management ──

    @strawberry.mutation
    async def toggle_scheduled_task(
        self, info: StrawberryInfo, task_id: str, enabled: bool
    ) -> MutationResult:
        """Enable or disable one of the caller's org's scheduled triggers (REQ-1003)."""
        require_capability(info, "query_development")  # REQ-1327: a trigger runs a statement
        from provisa.api.admin._table_ops import _get_pool
        from provisa.core.repositories import scheduled_trigger as trigger_repo

        pool = await _get_pool()
        async with pool.acquire() as conn:
            held = await trigger_repo.get(conn, task_id)
            if held is None:
                return MutationResult(
                    success=False,
                    message=f"Task {task_id!r} not found",
                    code="schema.task_not_found",
                    params={"task": task_id},
                )
            if enabled and held["kind"] in trigger_repo.RUN_AS_ROLE:
                from provisa.api.admin.capabilities import require_trigger_role

                # Enabling such a trigger sets it running as its role, so it is the same act
                # as saving one. Disabling one runs nothing and needs no role.
                require_trigger_role(info.context["request"], held["role"])
            if enabled and held["kind"] == "agent":
                # Enabling an agent trigger sets it acting as its person: the same act as saving
                # one, on a table their role reads (REQ-2471, review 5).
                refused = _ops.agent_trigger_table_refusal(info.context["request"], held)
                if refused is not None:
                    return refused
            await trigger_repo.set_enabled(conn, task_id, enabled)
        await _ops.reschedule_org_triggers()

        return MutationResult(
            success=True,
            message=f"Task {task_id!r} {'enabled' if enabled else 'disabled'}",
            code="schema.task_enabled" if enabled else "schema.task_disabled",
            params={"task": task_id},
        )

    @strawberry.mutation
    async def run_text_embedding(  # REQ-2282
        self, info: StrawberryInfo, table_id: int, column_name: str
    ) -> MutationResult:
        """Start the embedding of a ``natural_language`` column now, in the background."""
        return await _run_embedding(info, table_id, column_name)

    @strawberry.mutation
    async def pause_text_embedding(  # REQ-2282
        self, info: StrawberryInfo, table_id: int, column_name: str
    ) -> MutationResult:
        """Pause the embedding of a ``natural_language`` column, until it is resumed."""
        return await _set_embedding_paused(info, table_id, column_name, True)

    @strawberry.mutation
    async def resume_text_embedding(  # REQ-2282
        self, info: StrawberryInfo, table_id: int, column_name: str
    ) -> MutationResult:
        """Resume the paused embedding of a ``natural_language`` column, and run it."""
        return await _set_embedding_paused(info, table_id, column_name, False)

    @strawberry.mutation
    async def create_scheduled_task(  # REQ-1003, REQ-1004
        self,
        info: StrawberryInfo,
        id: str,
        name: str,
        kind: str,
        cron: Optional[str] = None,
        webhook_name: Optional[str] = None,
        args_json: Optional[str] = None,
        sql: Optional[str] = None,
        role: Optional[str] = None,
        on_table: Optional[str] = None,
        on_event: Optional[str] = None,
        command: Optional[str] = None,
        agent: Optional[str] = None,
    ) -> MutationResult:
        """Create a trigger -- on a cron schedule, or (REQ-2054) on a table's change or event --
        running a webhook, a SQL statement or a command, or starting an agent for the caller
        (REQ-2471), and register it live (REQ-1003/1004)."""
        require_capability(info, "query_development")  # REQ-1327: a trigger runs a statement
        return await _ops.create_scheduled_task_op(
            info.context["request"],
            id,
            name,
            cron,
            kind,
            webhook_name,
            args_json,
            sql,
            role,
            on_table=on_table,
            on_event=on_event,
            command=command,
            agent=agent,
        )

    @strawberry.mutation
    async def update_scheduled_task(  # REQ-2054
        self,
        info: StrawberryInfo,
        id: str,
        name: str,
        kind: str,
        cron: Optional[str] = None,
        webhook_name: Optional[str] = None,
        args_json: Optional[str] = None,
        sql: Optional[str] = None,
        role: Optional[str] = None,
        on_table: Optional[str] = None,
        on_event: Optional[str] = None,
        command: Optional[str] = None,
        agent: Optional[str] = None,
    ) -> MutationResult:
        """Give one of the org's triggers a new definition -- checked as a new one is -- and
        register it live; whether it is enabled stays as it was."""
        require_capability(info, "query_development")  # REQ-1327: a trigger runs a statement
        return await _ops.create_scheduled_task_op(
            info.context["request"],
            id,
            name,
            cron,
            kind,
            webhook_name,
            args_json,
            sql,
            role,
            on_table=on_table,
            on_event=on_event,
            command=command,
            agent=agent,
            replace=True,
        )

    @strawberry.mutation
    async def delete_scheduled_task(
        self, info: StrawberryInfo, task_id: str
    ) -> MutationResult:  # REQ-1003
        """Remove a scheduled trigger from config and the live scheduler."""
        require_capability(info, "query_development")  # REQ-1327: a trigger runs a statement
        return await _ops.delete_scheduled_task_op(task_id)

    @strawberry.mutation
    async def refresh_source_statistics(
        self, info: StrawberryInfo, source_id: str
    ) -> MutationResult:  # REQ-276
        """Run ANALYZE on all registered tables for a source (Phase AL).

        Triggers the engine to collect fresh table statistics, which improves the
        quality of join-order and broadcast decisions for federated queries.
        """
        require_capability(info, "source_registration")
        from provisa.api.app import state

        if state.federation_engine is None:
            return MutationResult(
                success=False,
                message="Query engine not available",
                code="schema.query_engine_unavailable",
            )

        pool = await _get_pool()
        if pool is None:
            return MutationResult(
                success=False,
                message="Database pool not available",
                code="schema.db_pool_unavailable",
            )

        async with pool.acquire() as conn:
            _res = await conn.execute_core(
                select(registered_tables.c.schema_name, registered_tables.c.table_name).where(
                    registered_tables.c.source_id == source_id
                )
            )
            rows = _res.fetchall()

        if not rows:
            return MutationResult(
                success=False,
                message=f"No tables registered for source {source_id!r}",
                code="schema.no_tables_for_source",
                params={"source": source_id},
            )

        analyzed: list[str] = []
        errors: list[str] = []
        source_catalog = state.catalog_for(source_id)

        engine = state.federation_engine
        for row in rows:
            full_name = f"{source_catalog}.{row.schema_name}.{row.table_name}"
            try:
                # REQ-1912: statistics are collected where the engine reads the table. A table
                # served from its replica is analyzed at its replica's address, in the store
                # (its source has no live attach to analyze); a live table at its registered name.
                registered = (source_catalog, row.schema_name, row.table_name)
                read = engine.read_address(*registered)
                if read != registered:
                    r_catalog, r_schema, r_table = read
                    await engine.analyze_landed_table(
                        catalog=r_catalog, schema=r_schema, table=r_table
                    )
                else:
                    await run_admin_maintenance_sql(
                        state, engine, f"ANALYZE {full_name}", "source statistics"
                    )
                analyzed.append(full_name)
            except Exception as exc:
                logging.getLogger(__name__).exception("ANALYZE %s failed", full_name)
                errors.append(f"{full_name}: {exc}")

        if errors:
            return MutationResult(
                success=False,
                message=f"ANALYZE completed with errors. OK={len(analyzed)} errors={errors}",
                code="schema.analyze_errors",
                params={"ok": len(analyzed), "errors": client_text(str(errors))},
            )
        return MutationResult(
            success=True,
            message=f"ANALYZE completed for {len(analyzed)} table(s) on source {source_id!r}",
            code="schema.analyze_completed",
            params={"count": len(analyzed), "source": source_id},
        )

    @strawberry.mutation
    async def compile_query(
        self, info: StrawberryInfo, input: CompileQueryInput
    ) -> list[CompileQueryResult]:  # REQ-161
        require_capability(info, "query_development")
        from provisa.api.admin import dev_queries
        from provisa.api.admin.capabilities import require_inspectable_role

        # REQ-1620: the role may be a comma-separated set (the explorer under "Role: All"); each
        # named role must be one the caller may inspect, and several compile as their meta-role --
        # the role a request naming that set is served as.
        from provisa.api.app import state as _state
        from provisa.security.meta_role import ensure_meta_role, refuse_named_meta_role

        named = sorted({r.strip() for r in input.role.split(",") if r.strip()})
        refuse_named_meta_role(named)
        for role_name in named:
            require_inspectable_role(info, role_name)
        role_id = named[0] if len(named) == 1 else ensure_meta_role(_state, named)
        variables = cast(dict, input.variables) if input.variables else None
        results = await dev_queries.compile_query(
            role_id,
            input.query,
            variables,
            flat_sql=input.flat_sql,
            flat_cypher=input.flat_cypher,
            node_only_cypher=input.node_only_cypher,
        )
        out = []
        for r in results:
            enf = r["enforcement"]
            out.append(
                CompileQueryResult(
                    sql=r["sql"],
                    semantic_sql=r["semantic_sql"],
                    engine_sql=r.get("engine_sql"),
                    direct_sql=r.get("direct_sql"),
                    route=r["route"],
                    route_reason=r["route_reason"],
                    sources=r["sources"],
                    root_field=r["root_field"],
                    canonical_field=r["canonical_field"],
                    column_aliases=[
                        ColumnAliasType(field_name=a["field_name"], column=a["column"])
                        for a in r["column_aliases"]
                    ],
                    enforcement=EnforcementType(
                        rls_filters_applied=enf.rls_filters_applied,
                        columns_excluded=enf.columns_excluded,
                        schema_scope=enf.schema_scope,
                        masking_applied=enf.masking_applied,
                        ceiling_applied=enf.ceiling_applied,
                        route=enf.route,
                    ),
                    optimizations=r["optimizations"],
                    warnings=r["warnings"],
                    compiled_cypher=r.get("compiled_cypher"),
                    cypher_error=r.get("cypher_error"),
                    compiled_sparql=r.get("compiled_sparql"),
                    sparql_error=r.get("sparql_error"),
                    apis=r["apis"],
                )
            )
        return out

    @strawberry.mutation
    async def deploy_view_to_db(self, info: StrawberryInfo, table_id: int) -> MutationResult:
        """Promote a virtual Provisa view to a real database view on its underlying native source."""
        require_capability(info, "table_registration")
        return await _ops.deploy_view_to_db(info, table_id)


async def _tables_carrying(conn: "Connection", tag_id: str) -> list[dict]:  # REQ-1384
    """The registered-table rows (with ``columns``) that carry ``tag_id`` as a table-level tag,
    whatever parameter value it was assigned with."""
    from provisa.core.models import base_tag_id
    from provisa.core.repositories import table as table_repo
    from provisa.core.repositories import tag as tag_repo
    from provisa.security.row_filters import tagged_table_ids

    carrying = tagged_table_ids(await tag_repo.list_assignments(conn)).get(
        base_tag_id(tag_id), set()
    )
    return [t for t in await table_repo.list_all(conn) if t["id"] in carrying]


async def _tag_filter_problem(  # REQ-1384, REQ-1676
    conn: "Connection", tag_id: str, table_id: int
) -> str | None:
    """Why ``table_id`` cannot take ``tag_id``, or None when it can: each row filter the tag
    carries is resolved against the table, the same check a rule gets at save, so a tag is
    never put on a table its filter cannot be applied to."""
    from provisa.compiler.rls_validate import validate_rls_predicate
    from provisa.core.models import base_tag_id
    from provisa.core.repositories import table as table_repo

    filters = await rls_repo.list_for_tag(conn, base_tag_id(tag_id))
    if not filters:
        return None
    registry = await table_repo.list_all(conn)
    naming = await rule_naming(conn)
    targets = [t for t in registry if t["id"] == table_id]
    from provisa.api.app import state  # noqa: PLC0415

    for rule in filters:
        # REQ-1366: the org's catalogs and field names, as the query path names its tables by.
        problem = validate_rls_predicate(
            rule["filter_expr"], targets, registry, state.source_catalogs, naming=naming
        )
        if problem is not None:
            return f"the tag's row filter for role {rule['role_id']!r} does not fit: {problem}"
    return None


async def _upsert_tag_rls_rule(
    info: StrawberryInfo, input: RLSRuleInput
) -> MutationResult:  # REQ-1384, REQ-1531, REQ-1676
    """A row filter on a tag: it applies to every table carrying the tag, AND-ed with the
    table's own (or its domain's) rule. Only a user tag that applies to tables takes one — a
    system or derived tag has no registry row for the rule to belong to."""
    from provisa.compiler.rls_validate import validate_rls_predicate
    from provisa.core.models import DERIVED_TAG_IDS, SYSTEM_TAG_IDS, base_tag_id
    from provisa.core.models import RLSRule as RLSRuleModel
    from provisa.core.repositories import table as table_repo
    from provisa.core.repositories import tag as tag_repo

    tag_id = input.tag_id or ""
    if input.table_id or input.domain_id:
        return MutationResult(
            success=False,
            message="An RLS rule targets exactly one of a table, a domain, an action or a tag",
            code="schema.rls_rule_invalid",
            params={"reason": "more than one target"},
        )
    if tag_id != base_tag_id(tag_id) or tag_id in SYSTEM_TAG_IDS + DERIVED_TAG_IDS:
        return MutationResult(
            success=False,
            message=(
                f"Tag {tag_id!r} cannot carry a row filter: only a user tag, named without a "
                "parameter value, takes one"
            ),
            code="schema.rls_rule_tag_not_user",
            params={"tag": tag_id},
        )
    pool = await _get_pool()
    async with pool.acquire() as conn:
        tag_row = await tag_repo.get(cast("Connection", conn), tag_id)
        if tag_row is None:
            return MutationResult(
                success=False,
                message=f"Tag {tag_id!r} not found",
                code="schema.tag_not_found",
                params={"tag": tag_id},
            )
        if "table" not in list(tag_row["applies_to"] or []):
            return MutationResult(
                success=False,
                message=f"Tag {tag_id!r} does not apply to tables, so it cannot carry a row filter",
                code="schema.rls_rule_tag_not_table",
                params={"tag": tag_id},
            )
        targets = await _tables_carrying(cast("Connection", conn), tag_id)
        # REQ-1531: the rule lands in the domain of every table the tag is on.
        require_right_in_domains(info, "masking_config", {t["domain_id"] for t in targets})
        if targets:
            registry = await table_repo.list_all(cast("Connection", conn))
            naming = await rule_naming(cast("Connection", conn))
            from provisa.api.app import state  # noqa: PLC0415

            # REQ-1366: the org's catalogs and field names, as the query path names its tables by.
            problem = validate_rls_predicate(
                input.filter_expr, targets, registry, state.source_catalogs, naming=naming
            )
        else:
            # No table carries the tag yet, so there is nothing to resolve a column against;
            # the predicate is checked for shape now and against each table as it is tagged
            # (_tag_filter_problem).
            # An empty registry names no table: the naming is the org's all the same.
            problem = validate_rls_predicate(
                input.filter_expr, [], [], naming=await rule_naming(cast("Connection", conn))
            )
        if problem is not None:
            return MutationResult(
                success=False,
                message=problem,
                code="schema.rls_rule_invalid",
                params={"reason": problem},
            )
        try:
            await rls_repo.upsert(
                cast("Connection", conn),
                RLSRuleModel(
                    tag_id=tag_id,
                    role_id=input.role_id,
                    filter=input.filter_expr,
                    description=input.description,
                    why=input.why,  # REQ-2094
                    rights=input.rights,  # REQ-2188
                    id=input.id,
                ),
                creating=input.creating,
            )
        except rls_repo.RuleRightTaken as refused:
            return right_taken(refused)
    await _rebuild_schemas()
    return MutationResult(
        success=True,
        message=f"RLS rule for tag {tag_id!r} / role {input.role_id!r} saved",
        code="schema.rls_rule_saved_tag",
        params={"tag": tag_id, "role": input.role_id},
    )


#: The objects a tag on which reaches a column a column rule governs (REQ-2278): the column, a
#: command's output column, and a term, whose pii its columns carry (REQ-2145).
_COLUMN_RULE_OBJECTS = ("column", "command_column", "term")


async def _rebuild_if_tag_governs(tag_id: str, object_type: str) -> None:  # REQ-1384, REQ-2278
    """A tag that carries a row filter decides which rows its tables' readers see, so putting
    it on a table or taking it off rebuilds the role contexts. A tag a column rule is keyed on
    decides whether its columns are hidden or masked, so putting it on a column (or a term) or
    taking it off does too, and the column comes under the rule, or is released, at once. Any
    other tag is annotation."""
    from provisa.core.models import base_tag_id

    from provisa.core.repositories import column_rule as column_rule_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        filtered = await rls_repo.tags_with_filters(cast("Connection", conn))
        ruled, _kinds = await column_rule_repo.keyed(cast("Connection", conn))
    if object_type == "table" and base_tag_id(tag_id) in filtered:
        await _rebuild_schemas()
    elif object_type in _COLUMN_RULE_OBJECTS and {tag_id, base_tag_id(tag_id)} & ruled:
        await _rebuild_schemas()


def _action_rule_target(action: dict) -> dict | None:  # REQ-1679
    """``action``'s response contract as the relation a row rule over it binds to (a
    registered-table row with ``columns``), or None when it declares no output columns: its rows
    are then returned as they are (action_governance.govern_action_rows), and no rule binds."""
    from provisa.api.data.action_governance import contract_columns

    cols = contract_columns(action)
    if cols is None:
        return None
    return {
        "table_name": action["name"],
        "alias": None,
        "domain_id": action.get("domain_id") or "",
        "columns": [
            {"column_name": c["name"], "data_type": c.get("type"), "alias": None} for c in cols
        ],
    }


def _calls_judged(rule: Any, source_types: Any) -> str | None:  # REQ-001
    """``call_rights.model_calls_refused`` for the deployment's engine."""
    from provisa.api.app import state
    from provisa.pgwire.call_rights import model_calls_refused

    return model_calls_refused(rule, source_types, state)


def _domain_rule_action_problem(
    filter_expr: str, domain_id: str, role_id: str, state: Any
) -> str | None:  # REQ-1366, REQ-1679
    """Why the row rule ``filter_expr`` of ``role_id`` on ``domain_id`` cannot be applied to an
    action of the domain, naming the action, or None. Each action of the domain that has no rule
    of its own for the role takes the domain's (action_governance._governance_context), so the
    rule is validated against each such action's response contract at save, as an action's own
    rule is."""
    from provisa.api.governed_model import model_in_force
    from provisa.compiler.rls_validate import validate_action_rls_predicate

    model = model_in_force(state)
    # A role holding no row rules has no context (state.rls_contexts): no action rule of its own.
    held = model.rls_contexts.get(role_id)
    own = set(held.action_rules) if held is not None else set()
    actions = [*state.tracked_functions.values(), *state.tracked_webhooks.values()]
    for action in sorted(actions, key=lambda a: a["name"]):
        if action.get("domain_id") != domain_id or action["name"] in own:
            continue
        target = _action_rule_target(action)
        if target is None:
            continue
        problem = validate_action_rls_predicate(
            filter_expr, target, state.source_catalogs, _calls_judged
        )
        if problem is not None:
            return f"Action {action['name']!r} of the domain takes this rule: {problem}"
    return None


async def _upsert_action_rls_rule(
    info: StrawberryInfo, input: RLSRuleInput
) -> MutationResult:  # REQ-1679
    """An RLS rule over an action's response contract: validated against the contract the way
    a table rule is validated against the table (REQ-1676), gated on the action's domain."""
    from provisa.api.app import state
    from provisa.compiler.rls_validate import validate_action_rls_predicate
    from provisa.core.models import RLSRule as RLSRuleModel

    name = input.action_name or ""
    if input.rights != ["R"]:  # REQ-2188
        return MutationResult(
            success=False,
            message=f"Action {name!r} takes only an R row rule: its rows are read",
            code="schema.rls_rule_invalid",
            params={"reason": "an action's rows are only read"},
        )
    action = state.tracked_functions.get(name) or (
        getattr(state, "tracked_webhooks", None) or {}
    ).get(name)
    if action is None:
        return MutationResult(
            success=False,
            message=f"Action not registered: {name}",
            code="schema.action_not_found",
            params={"action": name},
        )
    if action.get("domain_id"):
        require_right_in_domains(info, "masking_config", {action["domain_id"]})
    target = _action_rule_target(action)
    if target is None:
        return MutationResult(
            success=False,
            message=f"Action {name!r} declares no output columns; a row filter has nothing to bind to",
            code="schema.rls_rule_invalid",
            params={"reason": "no output contract"},
        )
    from provisa.api.app import state  # noqa: PLC0415

    # REQ-1366: the org's catalogs, as the query path names its tables by.
    problem = validate_action_rls_predicate(
        input.filter_expr, target, state.source_catalogs, _calls_judged
    )
    if problem is not None:
        return MutationResult(
            success=False,
            message=problem,
            code="schema.rls_rule_invalid",
            params={"reason": problem},
        )
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await rls_repo.upsert(
            cast("Connection", conn),
            RLSRuleModel(
                action_name=name,
                role_id=input.role_id,
                filter=input.filter_expr,
                description=input.description,
                why=input.why,  # REQ-2094
            ),
            creating=input.creating,
        )
    # See upsert_rls_rule's own matching rebuild — this action-RLS path bypasses that function
    # entirely (early-returns before it), so it needs the identical rebuild call itself.
    await _rebuild_schemas()
    return MutationResult(
        success=True,
        message=f"RLS rule for action {name!r} / role {input.role_id!r} saved",
        code="schema.rls_rule_saved_action",
        params={"action": name, "role": input.role_id},
    )


def _llm_limit(given: Any) -> Any:  # REQ-1174
    """An LLM limit input as the role model holds it; None when not given."""
    from provisa.core.models import LlmLimit

    return None if given is None else LlmLimit(amount=given.amount, unit=given.unit)
