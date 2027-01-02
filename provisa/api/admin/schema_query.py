# Copyright (c) 2026 Kenneth Stott
# Canary: b75c789d-0e17-4fa9-9e54-7f365ed36e5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
"""Admin GraphQL Query type — read-side resolvers for all config entities."""

from __future__ import annotations


import asyncio
import datetime
import logging
from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Optional, cast

from provisa.codesource.languages import CODE_SOURCE_TYPES
from provisa.api.admin.catalog_scope import CatalogScope, catalog_scope
from provisa.api.admin.jdbc_source_admin import JdbcSourceSetupType
from provisa.api.admin.engine_auth import run_admin_catalog_sql
from provisa.api.admin.secret_redaction import redact_url_password

import strawberry
from sqlalchemy import func, or_, select
from strawberry.types.info import Info as StrawberryInfo

from provisa.auth.role_grants import in_force as grant_in_force
from provisa.core.schema_org import (
    data_products,
    domains,
    registered_tables,
    relationships,
    roles,
    sources,
    table_columns,
    tracked_functions,
    tracked_webhooks,
    user_directory,
    user_role_assignments,
)

if TYPE_CHECKING:
    from provisa.compiler.view_definition import DefinitionJudge
    from provisa.core.database import Connection

from provisa.core.table_log import HELD_SCHEMA
from provisa.core.repositories import domain as domain_repo
from provisa.core.repositories import rls as rls_repo
from provisa.core.repositories.table import table_version
from provisa.security import domain_tree
from provisa.security.inheritance import held_by_role
from provisa.security.rights import SQL_CATALOG_TABLES
from provisa.security.row_filters import with_owner_grant
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import stage as _stage
from provisa.api.admin.capabilities import (
    allowed_domains_request,
    has_capability,
    require_capability,
    role_definitions_visible,
)
from provisa.api.admin._retired_objects import RetiredObjectType
from provisa.api.admin._text_embeddings import listed as _listed_embeddings
from provisa.api.admin.types import (
    ApprovalHookStatusType,
    CopiedTagType,
    TableInput,
    JoinThroughType,
    JsonScalar,
    CombinedFileType,
    FileColumnsDifferType,
    FileGlobPreviewType,
    AvailableColumnType,
    AvailableTableType,
    RoutineOutputType,
    CompanionImportSetType,
    ImportSetType,
    ReverseAliasSuggestionType,
    InstanceApiType,
    CacheStatsType,
    CacheTableStatType,
    CalendarType,
    ColumnDependentsType,
    ColumnDependentType,
    CrawledColumnType,
    CrawledFileType,
    CrawledTableType,
    CrawlResultType,
    DataProductFindingType,
    DataProductFindingsType,
    DataProductType,
    ListedNamesType,
    DomainType,
    GovDataSubjectsType,
    GovDataSubjectType,
    DqCheckBuildInput,
    DqCheckCatalogType,
    DqCheckColumnType,
    DqCheckDefinitionType,
    DqCheckInput,
    DqCheckKindType,
    DqCheckParamType,
    DqCheckType,
    DqContractTextType,
    DqContractType,
    QdrantVectorType,
    QueryPreviewType,
    HotTableStatType,
    ClusterNodeType,
    RegionChoicesType,
    KaggleDatasetType,
    MaterializeStoreInfoType,
    ReplicaBuildsType,
    ReplicaBuildType,
    ReplicaIndexType,
    MetricType,
    DatasetMetricType,
    MVType,
    RefreshPolicySummaryType,
    RegisteredTableType,
    RelationshipType,
    CodeResolverType,
    IncrementalOptionType,
    RLSRuleType,
    RoleType,
    ScheduledTaskType,
    TriggerLoadRunType,
    TriggerLoadTotalType,
    TriggerLoadType,
    TextEmbeddingType,
    SourceType,
    SystemHealthType,
    TableAccessType,
    TextProposalType,
    EmbeddingEstimateType,
    LibraryCitationType,
    TagAssignmentType,
    TagParamValueType,
    TagTargetInput,
    TechnicalScopeType,
    TagType,
    OwnerFieldType,
    UserSummaryType,
    ViewMetricsInput,
)

from provisa.api.admin.schema_helpers import (
    _call_llm,
    _dynamic_openapi_columns,
    _ensure_openapi_spec,
    _fetch_table_with_columns,
    table_listing,
    _get_pool,
)

_tracer = _get_tracer(__name__)


from provisa.api.admin.discovery_resilience import discovery_fallback  # noqa: E402
from provisa.api.admin._row_mappers import (  # noqa: E402
    _source_from_row,
    _domain_from_row,
    _role_from_row,
    _rel_from_row,
    _rls_from_row,
)
from provisa.api.admin.schema_common import (  # noqa: E402
    CreationRequestType,
    _resolve_admin_context,
)
from provisa.core.models import DERIVED_SOURCE_ID, SCAN_TRIGGER_ID  # noqa: E402
from provisa.core.secrets_store import bound_to_request_org as _bound_to_request_org  # noqa: E402


def _safe_store_ref(engine: Any) -> str | None:
    """The engine's materialization-store DSN without its credential, or None when unconfigured.
    ``engine`` is the EngineRuntime, whose accessor is ``materialize_store_dsn`` (NOT
    ``materialize_store`` — that lives on the wrapped FederationEngine). Best-effort so an
    unconfigured store still renders the engine + MV count instead of the whole field failing
    (which blanked both tiles to "—")."""
    from provisa.federation.engine import MaterializeStoreUnconfigured

    try:
        return redact_url_password(engine.materialize_store_dsn())
    except MaterializeStoreUnconfigured:
        return None


# REQ-1327: the Cache page's Materialized tab opens to either right.
_MATERIALIZED_READERS = ("observability", "table_registration")


def _require_materialized_read(info: StrawberryInfo) -> None:  # REQ-1327
    if not any(has_capability(info, right) for right in _MATERIALIZED_READERS):
        raise PermissionError(f"Missing capability: one of {', '.join(_MATERIALIZED_READERS)}")


# Local-file store schemes: each running instance writes its OWN copy (no cross-instance coordination).
# Everything else (remote Postgres, object-store/warehouse) is a shared store. Driver suffixes
# (``sqlite+pysqlite``) are stripped before the check.
_INSTANCE_LOCAL_STORE_SCHEMES = frozenset({"sqlite", "duckdb"})


def _engine_reaches_live(state: Any, source_type: str) -> bool:
    """Whether the bound engine reads ``source_type`` live through its own connector (REQ-840).

    Membership in ``engine.connectors`` alone is not the test: ``FederationEngine.complete_reach``
    (engine.py) adds a FETCH land connector for every type the engine does not attach, so under a
    native engine (DuckDB) every landable type is present. The live test is the connector's
    mechanism — ATTACH/SCAN (``LIVE_IN_PLACE``), the same test ``app_loaders`` applies to catalog
    naming (REQ-1730). A type the engine only lands (FETCH) is read — and so typed — by the app's
    own native reader (REQ-1672)."""
    from provisa.federation.connector_base import LIVE_IN_PLACE

    connector = state.federation_engine.engine.connectors.get(source_type)
    return connector is not None and connector.mechanism in LIVE_IN_PLACE


# REQ-1672/REQ-1730: types whose native schema/table lister dials the address the source declares
# (hive_s3: its S3 endpoint). That address is the ENGINE-visible one, so under an engine that reads
# the type live (Trino's hive connector) the app is not the reader and the listing goes through the
# engine's catalog, as the column metadata already does (resolve_available_columns_metadata).
# mongodb likewise: the app lists its collections only where no engine attach does.
_ENGINE_ADDRESSED_LISTERS = frozenset({"hive_s3", "mongodb"})


async def _engine_lists(state: Any, source_id: str, source_type: str) -> bool:
    """Whether the source's schemas and tables are listed through the bound engine rather than
    the app's own native lister: a type in ``_ENGINE_ADDRESSED_LISTERS`` that the engine reads
    live and holds an attach of."""
    from provisa.api.admin.introspect import unattached_source

    return (
        source_type in _ENGINE_ADDRESSED_LISTERS
        and _engine_reaches_live(state, source_type)
        and await unattached_source(state, source_id) is None
    )


def _is_instance_local_store(store_ref: str | None) -> bool:
    """Classify a resolved materialization-store DSN as instance-local (a local file store) vs shared.

    Instance-local means a per-instance copy: behind a load balancer / multiple instances the copies
    diverge (eventual consistency). Keyed on the DSN scheme, so it reflects a Settings ``store_url``
    override as well as the engine default (e.g. the embedded DuckDB/SQLite zero-config store)."""
    if not store_ref:
        return False
    scheme = store_ref.split("://", 1)[0].split("+", 1)[0].strip().lower()
    return scheme in _INSTANCE_LOCAL_STORE_SCHEMES


def _dq_kind(kind: dict) -> DqCheckKindType:  # REQ-1443 clause 7
    """One catalog entry as the picker receives it."""
    return DqCheckKindType(
        check_type=kind["check_type"],
        scope=kind["scope"],
        params=[DqCheckParamType(**p) for p in kind["params"]],
        comparators=kind["comparators"],
        metrics=kind["metrics"],
        levels=kind["levels"],
        threshold_units=kind["threshold_units"],
    )


async def _listed_tables(conn: Any, scope: CatalogScope) -> list[tuple[int, str]]:
    """(table id, domain id) of every registered table the caller is answered (REQ-1958)."""
    _res = await conn.execute_core(select(registered_tables.c.id, registered_tables.c.domain_id))
    return [(r.id, r.domain_id) for r in _res.fetchall() if scope.lists_table(r.id)]


async def _listed_sources(conn: Any, scope: CatalogScope) -> set[str]:
    """The sources holding a table the caller is answered (REQ-1958)."""
    _res = await conn.execute_core(
        select(registered_tables.c.id, registered_tables.c.domain_id, registered_tables.c.source_id)
    )
    return {r.source_id for r in _res.fetchall() if scope.lists_table(r.id)}


async def _with_withdrawn(
    conn: Any, info: StrawberryInfo, include_withdrawn: bool, rows: list[dict]
) -> list[RelationshipType]:  # REQ-1921
    """``rows`` (relationships, each with its ends' ids) as the admin lists them: one with an end
    (or its junction) withdrawn or retired is withdrawn -- derived, stored nowhere -- and left
    out, unless ``include_withdrawn`` and the caller may preview each withdrawn end, when it is
    listed marked withdrawn. A retired end is previewed by no one."""
    from dataclasses import replace

    from provisa.api.admin.withdrawn import (
        edge_ends,
        preview_reach,
        previews,
        retired_table_ids,
        withdrawn_table_domains,
    )

    withdrawn = await withdrawn_table_domains(conn)
    retired = await retired_table_ids(conn)
    reach = preview_reach(info) if include_withdrawn else frozenset()
    via = await _via_columns(conn, rows)
    listed: list[RelationshipType] = []
    for row in rows:
        ends = edge_ends(row)
        out = [t for t in ends if t in withdrawn or t in retired]
        columns = () if row["via_table_id"] is None else via[row["via_table_id"]]
        if not out:
            listed.append(_rel_from_row(row, columns))
        elif not any(t in retired for t in out) and all(previews(reach, withdrawn[t]) for t in out):
            listed.append(replace(_rel_from_row(row, columns), withdrawn=True))
    return listed


async def _via_columns(conn: Any, rows: list[dict]) -> dict[int, list[str]]:
    """REQ-1586: the registered columns of each table ``rows`` go through, in order, read once
    for the listing (an edge's properties are those that are no key of its join)."""
    ids = {int(r["via_table_id"]) for r in rows if r["via_table_id"] is not None}
    found: dict[int, list[str]] = {i: [] for i in ids}
    if not ids:
        return found
    res = await conn.execute_core(
        select(table_columns.c.table_id, table_columns.c.column_name)
        .where(table_columns.c.table_id.in_(sorted(ids)), table_columns.c.retired.is_(False))
        .order_by(table_columns.c.table_id, table_columns.c.id)
    )
    for r in res.fetchall():
        found[int(r.table_id)].append(str(r.column_name))
    return found


async def _listed_relationships(
    conn: Any, scope: CatalogScope, rows: list[RelationshipType]
) -> list[RelationshipType]:
    """The relationships among what the caller is answered (REQ-1958): its source table and
    column, its target table and column where it has one, and the table it goes through."""
    if scope.whole:
        return rows

    def _lists(table_id: int | None, column: str | None) -> bool:
        if table_id is None:
            return True  # no such end: a relationship to a function has no target table
        if column == _HAS_TABLE_KEY:
            column = None  # a HAS_TABLE row anchors the table itself, by its id: no column
        # A composite key lists its columns comma-separated (REQ-1586).
        columns = [c.strip() for c in column.split(",")] if column else [None]
        return all(scope.lists_column(table_id, c) for c in columns)

    return [
        r
        for r in rows
        if _lists(r.source_table_id, r.source_column)
        and _lists(r.target_table_id, r.target_column)
        and _lists(r.via_table_id, None)
    ]


def _trim_sources(scope: CatalogScope, tag: CopiedTagType) -> None:  # REQ-1375
    """Leave in ``tag`` the source columns the caller reads, and count the others."""
    told = [
        source
        for source, (table_id, column) in zip(tag.sources, tag.read_from, strict=True)
        if table_id is not None and scope.lists_column(table_id, column)
    ]
    tag.sources, tag.hidden = told, len(tag.sources) - len(told)


def _trim_table(
    scope: CatalogScope, table: RegisteredTableType, judge: "DefinitionJudge"
) -> RegisteredTableType:
    """``table`` as the caller is answered it (REQ-1958): the columns it administers or is
    served, and grant lists, mask settings and the view's SQL only with ``view_governance``
    (REQ-1134) -- and the view's SQL only where it names nothing the caller cannot read
    (REQ-2426, ``judge``), else withheld with the reason."""
    columns = scope.answered_columns(
        {
            "id": table.id,
            "domain_id": table.domain_id,
            "columns": [
                {
                    "column_name": c.column_name,
                    "visible_to": c.visible_to,
                    "scope": c.scope,
                    "native_filter_type": c.native_filter_type,
                }
                for c in table.columns
            ],
        }
    )
    if columns is not None:
        left_out = {c.column_name for c in table.columns} - set(columns)
        table.columns = [c for c in table.columns if c.column_name in columns]
        table.copied_tags = [t for t in table.copied_tags or () if t.column not in left_out]
    if not scope.whole:
        for tag in table.copied_tags or ():
            _trim_sources(scope, tag)
    if scope.governance and not scope.whole and table.view_sql is not None:
        shown = judge.shown(table.view_sql, lambda table_id: scope.served.get(table_id, set()))
        table.view_sql, table.view_sql_withheld = shown.sql, shown.withheld
        if shown.withheld is not None:  # REQ-1922: nor named as what its columns' rules came from
            for column in table.columns:
                column.masks_copied_from = column.readers_copied_from = None
            table.copied_tags = None
    if not scope.governance:
        table.view_sql = None
        table.write_grants = None  # REQ-2074: who may write is governance, as who may read is
        for column in table.columns:
            column.visible_to = None
            column.masks = None
            column.masks_copied_from = column.readers_copied_from = None
        table.copied_tags = None
    return table


def _sees_metric(info: StrawberryInfo, row: Any) -> bool:
    """REQ-1958: a metric is listed to a caller whose acting role it is granted to; administering
    metrics does not widen it (REQ-2152)."""
    from provisa.api.app import state
    from provisa.security.meta_role import acting_roles

    scope = catalog_scope(info)
    if scope.whole:
        return True
    granted = list(row["visible_to"])
    return scope.role is not None and any(r in granted for r in acting_roles(state, scope.role))


def _sees_agent(info: StrawberryInfo, row: Any) -> bool:
    """REQ-2465: an agent is named to a caller entitled to it (within the roles it is granted to),
    and to one who may define agents in its domain."""
    from provisa.api.admin.capabilities import holds_right_in_domains
    from provisa.api.app import state
    from provisa.entitlements.runtime import reaches_agent

    scope = catalog_scope(info)
    if scope.whole or holds_right_in_domains(info, "agent_rw", {row["domain_id"]}):
        return True
    return scope.role is not None and reaches_agent(state, scope.role, row)


#: The source "column" of a HAS_TABLE row: the table's own id, a literal, no column of it.
_HAS_TABLE_KEY = "__table_id__"


async def _has_table_synthetic_relationships(conn: Any) -> list[RelationshipType]:
    """Virtual HAS_TABLE rows mirroring context.py's _register_meta_synthetic_joins.

    That function anchors every data row to its own registered_tables definition via a
    constant join (never a persisted relationships row, since the join key is a literal
    string, not a real FK column) — so the graph explorer's drop-onto-canvas feature, which
    only reads persisted relationships, never saw it. Synthesizing it here (not persisting
    it) keeps the single runtime join definition as the source of truth.
    """
    meta_res = await conn.execute_core(
        select(registered_tables.c.id, registered_tables.c.table_name).where(
            registered_tables.c.domain_id == "meta",
            registered_tables.c.table_name == "registered_tables",
        )
    )
    meta_row = meta_res.fetchone()
    if not meta_row:
        return []
    meta_id, meta_table_name = meta_row
    src_res = await conn.execute_core(
        select(
            registered_tables.c.id,
            registered_tables.c.table_name,
            registered_tables.c.domain_id,
        ).where(registered_tables.c.domain_id != "meta")
    )
    return [
        RelationshipType(
            id=f"meta:has_table:{r.id}",
            source_table_id=r.id,
            target_table_id=meta_id,
            source_table_name=r.table_name,
            source_domain_id=r.domain_id or "",
            target_table_name=meta_table_name,
            source_column=_HAS_TABLE_KEY,
            target_column="id",
            cardinality="many-to-one",
            materialize=False,
            refresh_interval=300,
            target_function_name=None,
            function_arg=None,
            # REQ-2371: a table's rows and the row describing the table are different things;
            # the edge is built in, so its kind is fixed, not suggested.
            relation_kind="related",
            relation_kind_confirmed=True,
            needs_review=False,
            alias="HAS_TABLE",
            graphql_alias=None,
            computed_cypher_alias=None,
            cypher_type="HAS_TABLE",
            disable_cypher=False,
            same_entity=False,
            via_table_id=None,
            via_table_name=None,
            via_source_column=None,
            via_target_column=None,
            via_type_column=None,
            via_type_value=None,
            via_label_source=None,
            shape="direct",
            properties=[],
        )
        for r in src_res.fetchall()
    ]


def _names_read(state: Any, scope: CatalogScope) -> Callable[[str], bool]:
    """Whether the caller is served a column of every registered table named ``name`` (a name
    held by a table it is not served is not told) -- for the observability lists, which name
    tables rather than address them (REQ-2152, ruling Q3)."""
    ids: dict[str, list[int]] = {}
    # The compiled tables and the withdrawn ones, which no context compiles: the scope serves a
    # withdrawn table by its stored columns to its stewards (catalog_scope, REQ-1921), so its
    # kept builds are theirs to see as well.
    inputs = state.role_build_inputs
    for t in [*state.tables, *inputs["withdrawn_tables"]]:
        ids.setdefault(t["table_name"], []).append(t["id"])

    def _reads(name: str) -> bool:
        if scope.whole:
            return True
        bare = name.split(".")[-1]
        return bare in ids and all(scope.lists_table(i) for i in ids[bare])

    return _reads


def _mvs_read(state: Any, scope: CatalogScope) -> list[Any]:
    """The materialized views over tables the caller reads (REQ-2152 Q3, REQ-1327): the rows of
    the Materialized tab and the count on its store tile."""
    reads = _names_read(state, scope)

    def _readable(mv: Any) -> bool:
        if mv.table_id is not None:  # a registered view's build: read as that view is
            return scope.whole or scope.lists_table(mv.table_id)
        return all(reads(name) for name in mv.source_tables)

    return [mv for mv in state.mv_registry.all() if _readable(mv)]


async def _table_region_maps(
    state: Any,
) -> tuple[dict[int, str | None], dict[tuple[str, str, str], str | None]]:
    """REQ-1922: the stored home region of every registered table, by table id and by
    (source_id, schema, table). The hot-tables and replica-status lists stamp each row with its
    table's region from these, so they carry a region column and filter by region like the other
    admin lists -- without a client-side join. Empty when the org's control plane is not open.
    Registered tables are the model: read through the org's model store, never its state store."""
    from provisa.api.admin.db_queries import fetch_tables

    by_id: dict[int, str | None] = {}
    by_key: dict[tuple[str, str, str], str | None] = {}
    model_db = getattr(state, "model_db", None)
    if model_db is None:
        return by_id, by_key
    async with model_db.acquire() as conn:
        for d in await fetch_tables(conn):
            by_id[d["id"]] = d.get("region")
            by_key[(d["source_id"], d["schema_name"], d["table_name"])] = d.get("region")
    return by_id, by_key


def _owner_summary(user_id: str, display_name, email, *, contact: bool) -> UserSummaryType:
    return UserSummaryType(
        user_id=user_id if contact else None,
        display_name=display_name,
        email=email if contact else None,
    )


async def _assignments_in_scope(conn, rows: list[dict], scope: frozenset[str]) -> list[dict]:
    """The tag assignments whose object sits in a domain the caller reaches.

    An assignment's domain comes from its object: a table or column from the registered table's
    domain; a relationship only when BOTH its source and target tables' domains are reachable; a command (tracked function or webhook)
    from its own domain; a source from its ``allowed_domains`` (reachable when any of them is); a
    data product from its domain (REQ-1634); a row rule from the domains it decides rows in, all
    of which must be reachable (REQ-2208). A glossary term's tag is read as the term is
    (REQ-2145), and a library document's or section's as the document is (REQ-2208). An
    object with no domain (an empty domain id, or a source with no ``allowed_domains``) is not
    restricted by a domain scope and stays visible. An assignment whose object cannot be found is
    dropped: it cannot be shown to be in scope.
    """
    table_domain = {
        r.id: r.domain_id
        for r in (
            await conn.execute_core(select(registered_tables.c.id, registered_tables.c.domain_id))
        ).fetchall()
    }
    rel_tables = {
        r.id: [t for t in (r.source_table_id, r.target_table_id) if t is not None]
        for r in (
            await conn.execute_core(
                select(
                    relationships.c.id,
                    relationships.c.source_table_id,
                    relationships.c.target_table_id,
                )
            )
        ).fetchall()
    }
    source_domains = {
        r.id: list(r.allowed_domains or [])
        for r in (
            await conn.execute_core(
                select(sources.c.id, sources.c.allowed_domains).where(
                    sources.c.retired.is_(False)  # REQ-2248
                )
            )
        ).fetchall()
    }
    command_domain: dict[str, str] = {}
    for registry in (tracked_functions, tracked_webhooks):
        for r in (
            await conn.execute_core(select(registry.c.name, registry.c.domain_id))
        ).fetchall():
            command_domain[r.name] = r.domain_id
    kinds = {r["object_type"] for r in rows}
    from provisa.core.glossary import readable_term
    from provisa.reference_library.retrieve import readable as library_readable

    product_domain: dict[str, str] = {}
    if "product" in kinds:  # REQ-1634
        product_domain = {
            r.id: r.domain_id
            for r in (
                await conn.execute_core(select(data_products.c.id, data_products.c.domain_id))
            ).fetchall()
        }
    term_domain: dict[int, set[str]] = {}
    if "term" in kinds:  # REQ-2145
        from provisa.core.repositories.glossary import term_domains

        term_domain = await term_domains(conn)
    document_domains: dict[int, set[str]] = {}
    if kinds & {"document", "section"}:  # REQ-2208
        from provisa.reference_library import store

        document_domains = {d.id: set(d.domains) for d in await store.documents(conn)}

    def reachable(domain: str) -> bool:
        return domain == "" or domain in scope

    def visible(row: dict) -> bool:
        kind = row["object_type"]
        if kind in ("table", "column"):
            return row["table_id"] in table_domain and reachable(table_domain[row["table_id"]])
        if kind == "relationship":
            # A relationship names both its tables, so both must be in scope (a function target
            # has no table and adds none).
            ends = rel_tables.get(row["relationship_id"])
            return ends is not None and all(
                t in table_domain and reachable(table_domain[t]) for t in ends
            )
        if kind == "source":
            allowed = source_domains.get(row["source_id"])
            return allowed is not None and (not allowed or any(d in scope for d in allowed))
        if kind == "command":
            return row["command_name"] in command_domain and reachable(
                command_domain[row["command_name"]]
            )
        if kind == "product":
            return row["product_id"] in product_domain and reachable(
                product_domain[row["product_id"]]
            )
        if kind == "term":  # read as the term is (REQ-1593): its domains, or the whole org's
            # A term absent from term_domains is unscoped, which every glossary reader reaches.
            return readable_term(scope, term_domain.get(row["term_id"], set()))
        if kind in ("document", "section"):  # read as the library document is (REQ-2185)
            return row["document_id"] in document_domains and library_readable(
                scope, document_domains[row["document_id"]]
            )
        if kind == "domain":  # REQ-1375 (amended 2026-12-08): the domain itself
            return reachable(row["domain_id"])
        if kind == "rls_rule":  # REQ-2208: the domains the rule decides rows in
            return row["rls_rule_id"] in rule_domains and all(
                reachable(d) for d in rule_domains[row["rls_rule_id"]]
            )
        # REQ-2208: a role is in no domain, and a metric or an agent (REQ-2465) is listed by its
        # grant, not its domains (_assignments_on_readable).
        return kind in ("role", "metric", "agent")

    from provisa.api.admin.domain_guard import DomainLookupError
    from provisa.api.admin.domain_guard import rule_domains as _rule_domains

    rule_domains: dict[int, set[str]] = {}
    for rule_id in {r["rls_rule_id"] for r in rows if r["object_type"] == "rls_rule"}:
        try:
            rule_domains[rule_id] = await _rule_domains(conn, rule_id)
        except DomainLookupError:
            continue
    return [r for r in rows if visible(r)]


def citation_type(citation: Any) -> LibraryCitationType:  # REQ-2208
    """A library citation (reference_library.citations.Citation) as the admin API answers it."""
    return LibraryCitationType(
        document_id=citation.document_id,
        document_title=citation.document_title,
        document_source=citation.document_source,
        section_heading=citation.section_heading,
        section_page=citation.section_page,
        text_sha256=citation.text_sha256,
        cited_by=citation.cited_by,
        cited_at=citation.cited_at.isoformat(),
        state=citation.state,
        needs_review=citation.needs_review,
        heading_path=citation.heading_path,
    )


async def readable_tag_assignments(
    request: Any, conn: "Connection", rows: list[dict]
) -> list[dict]:  # REQ-2208
    """:func:`_readable_assignments` for a REST handler's ``request``: the one read gate on tag
    assignments, wherever they are listed."""
    import types as _types

    return await _readable_assignments(
        cast(StrawberryInfo, _types.SimpleNamespace(context={"request": request})), conn, rows
    )


async def _readable_assignments(
    info: StrawberryInfo, conn: "Connection", rows: list[dict]
) -> list[dict]:  # REQ-2152, REQ-2208
    """The one read gate on tag assignments: each is answered only when the caller may read the
    object it is on. A table, column, relationship, command, source, data product, row rule,
    glossary term, library document or section by the domains the caller reaches (None =
    unrestricted: dev mode, single-domain mode, or a role whose domain_access is "*"), the same
    scope the admin gates compute (:func:`_assignments_in_scope`); and a row rule, role or metric
    by the right to read that rule, role definition or metric (:func:`_assignments_on_readable`).
    """
    scope = allowed_domains_request(info.context["request"])
    if scope is not None:
        rows = await _assignments_in_scope(conn, rows, scope)
    return await _assignments_on_readable(info, conn, rows)


async def _assignments_on_readable(
    info: StrawberryInfo, conn: "Connection", rows: list[dict]
) -> list[dict]:  # REQ-2152, REQ-2208
    """The tag assignments whose object the caller may read: a tag on a row rule is read only by
    a reader of row rules (access_config, the rules' own listing gate), one on a role only by
    whoever may read the role's definition, one on a metric only by a caller the metric is
    granted to, one on an agent only by whoever may read the agent. Every other assignment is
    left to the domain scope."""
    from provisa.core.repositories import agent as agent_repo
    from provisa.core.repositories import metric as metric_repo

    kinds = {r["object_type"] for r in rows}
    reads_rules = "rls_rule" not in kinds or has_capability(info, "access_config")
    role_visible = None
    if "role" in kinds:
        request = info.context["request"]
        identity = getattr(request.state, "identity", None)
        role_visible = role_definitions_visible(request, getattr(identity, "roles", []))
    metric_rows = (
        {m["name"]: m for m in await metric_repo.list_all(conn)} if "metric" in kinds else {}
    )
    agent_rows = {a["name"]: a for a in await agent_repo.list_all(conn)} if "agent" in kinds else {}

    def readable(row: dict) -> bool:
        kind = row["object_type"]
        if kind == "rls_rule":
            return reads_rules
        if kind == "role":
            return role_visible is not None and role_visible(row["role_id"])
        if kind == "metric":
            metric = metric_rows.get(row["metric_name"])
            return metric is not None and _sees_metric(info, metric)
        if kind == "agent":  # REQ-2465
            agent = agent_rows.get(row["agent_name"])
            return agent is not None and _sees_agent(info, agent)
        return True

    return [r for r in rows if readable(r)]


async def _visible_triggers(info: StrawberryInfo) -> list[dict]:
    """The caller's org's triggers, from its model, that the caller is shown: REQ-2152 (Q3), a
    trigger on a table's change or event names that table, so it is shown only to a caller who
    reads the table."""
    from provisa.api.admin._table_ops import _get_pool
    from provisa.api.app import state
    from provisa.core.repositories import scheduled_trigger as trigger_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await trigger_repo.list_all(conn)
    reads = _names_read(state, catalog_scope(info))
    return [row for row in rows if row["on_table"] is None or reads(row["on_table"])]


async def _text_scan_task(run: dict | None) -> ScheduledTaskType | None:
    """The scan of text for entities as the Triggers page lists it (REQ-2282, REQ-2054), its last
    ``run`` as kept; None for a demo template, which has none (REQ-2006)."""
    from provisa.api._entity_text import scan_interval
    from provisa.api.admin._table_ops import _get_pool
    from provisa.api.app import state
    from provisa.core.org_ids import is_template_org
    from provisa.core.request_context import active_env, require_current_org
    from provisa.scheduler import text_scan

    org_id = require_current_org()
    if is_template_org(org_id):
        return None
    pool = await _get_pool()
    async with pool.acquire() as conn:
        minutes = await scan_interval(conn)
    scheduler = state._scheduler
    job = None if scheduler is None else scheduler.get_job(text_scan.job_id(org_id, active_env()))
    due = None if job is None else job.next_run_time
    return ScheduledTaskType(
        id=SCAN_TRIGGER_ID,
        name="Text scan for entities",
        fires_on="schedule",
        cron_expression=None,
        every_minutes=minutes,
        on_table=None,
        on_event=None,
        webhook_url=None,
        kind="text_scan",
        sql=None,
        command=None,
        agent=None,
        person=None,
        role=None,
        enabled=True,
        last_run_at=None if run is None else run["ran_at"].isoformat(),
        last_outcome=None if run is None else run["outcome"],
        last_error=None if run is None else run["error"],
        last_fired_by=None,
        next_run_at=None if due is None else due.isoformat(),
    )


async def erd_relationships(
    conn: Any, info: Any, include_withdrawn: bool = False
) -> list[RelationshipType]:
    """Every relationship the ERD lists to the caller behind ``info``: the registered ones, those
    the entities generate and the system's own (``all_relationships``)."""
    from provisa.api.admin.generated_relationships import (
        generated_relationships,
        ops_links,
    )

    _st = registered_tables.alias("st")
    _tt = registered_tables.alias("tt")
    # REQ-1586: same junction resolution as `relationships` — the ERD reads these rows too.
    _vt = registered_tables.alias("vt")
    _res = await conn.execute_core(
        select(
            relationships,
            _st.c.table_name.label("source_table_name"),
            _st.c.domain_id.label("source_domain_id"),
            _tt.c.table_name.label("target_table_name"),
            _vt.c.table_name.label("via_table_name"),
        )
        .select_from(
            relationships.join(_st, relationships.c.source_table_id == _st.c.id)
            .join(_tt, relationships.c.target_table_id == _tt.c.id, isouter=True)
            .join(_vt, relationships.c.via_table_id == _vt.c.id, isouter=True)
        )
        .where(
            relationships.c.id.not_like("gql_auto__%"),
            relationships.c.retired.is_(False),  # REQ-2248
        )
        .order_by(relationships.c.id)
    )
    scope = catalog_scope(info)
    listed = [dict(r._mapping) for r in _res.fetchall()]
    listed += await generated_relationships(cast("Connection", conn))  # REQ-2281
    listed += ops_links(scope)
    rows = await _with_withdrawn(conn, info, include_withdrawn, listed)
    rows.extend(await _has_table_synthetic_relationships(conn))
    return await _listed_relationships(conn, scope, rows)


@strawberry.type
class Query:  # REQ-021, REQ-042
    @strawberry.field
    async def calendars(
        self, info: StrawberryInfo
    ) -> list["CalendarType"]:  # REQ-962  # pyright: ignore[reportUnusedParameter]
        """Every registered snapshot-boundary calendar version (REQ-962) — feeds the snapshot-schedule
        config (a calendar picker) and confirms which calendars a periodic MV may reference."""
        require_capability(info, "table_registration")
        from provisa.core.repositories import calendar as calendar_repo

        pool = await _get_pool()
        async with pool.acquire() as conn:
            rows = await calendar_repo.list_all(cast("Connection", conn))
        return [
            CalendarType(
                name=r["name"],
                version=r["version"],
                base_system=r["base_system"],
                tz=r["tz"],
                fiscal_anchor_month=r["fiscal_anchor_month"],
                fiscal_anchor_day=r["fiscal_anchor_day"],
                retail_anchor=r["retail_anchor"].isoformat() if r["retail_anchor"] else None,
                week_start=r["week_start"],
                holidays=list(r["holidays"] or []),
                weekend=list(r["weekend"] or [5, 6]),
                day_close=r["day_close"],
            )
            for r in rows
        ]

    @strawberry.field
    async def table_metrics(
        self, info: StrawberryInfo, table_id: int
    ) -> list["DatasetMetricType"]:  # REQ-2243
        """The governed metrics a dataset uses -- the metrics a view declared from metrics closes,
        or those whose expression references the table -- each with its name, description, AI
        definition and the glossary term it names. Listed as the caller's acting role may see them
        (visible_to, as ``metrics``); no expression is shown."""
        from provisa.api.admin._metric_views import dataset_metrics

        pool = await _get_pool()
        async with pool.acquire() as conn:
            rows = await dataset_metrics(cast("Connection", conn), table_id)
        return [
            DatasetMetricType(
                name=r["name"],
                description=r["description"],
                ai_context=r["ai_context"],
                term=r["term"],
                term_definition=r["term_definition"],
                term_calculation_method=r["term_calculation_method"],
            )
            for r in rows
            if _sees_metric(info, r)
        ]

    @strawberry.field
    async def retired_model_objects(
        self, info: StrawberryInfo
    ) -> list[RetiredObjectType]:  # REQ-2248
        """The retired tables, columns, relationships, tags and metrics the caller may act on,
        with who retired each, when and why: what the ordinary lists leave out, to restore."""
        from provisa.api.admin._retired_objects import retired_objects
        from provisa.api.admin.capabilities import require_capability

        require_capability(info, "table_registration")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await retired_objects(info, cast("Connection", conn))

    @strawberry.field
    async def metrics(self, info: StrawberryInfo) -> list["MetricType"]:  # REQ-1317, REQ-1958
        """The governed metric definitions the caller may see — feeds the metric admin panel
        (REQ-1317); fact-derived metrics carry ``from_fact`` (REQ-1320). Every caller sees the
        metrics its acting role is granted (``visible_to``; a meta-role by any member), the
        right that saves one included (REQ-2152)."""
        from provisa.api.admin._metric_links import MetricLinks
        from provisa.api.admin.domain_guard import derived_metric_domains
        from provisa.api.admin.read_rights import reader_for
        from provisa.compiler.metric_dimensions import metric_dimensions, served_dimensions
        from provisa.core.models import Metric
        from provisa.core.repositories import metric as metric_repo
        from provisa.core.repositories import relationship as relationship_repo
        from provisa.core.repositories import table as table_repo
        from provisa.core.repositories.glossary import term_domains
        from provisa.entitlements.owners import METRICS, fields_of

        pool = await _get_pool()
        async with pool.acquire() as conn:
            rows = await metric_repo.list_all(cast("Connection", conn))
            tables = await table_repo.list_all(cast("Connection", conn))
            relationships = await relationship_repo.list_all(cast("Connection", conn))
            # REQ-2342: the people each metric's Owner field names.
            owner_fields = await fields_of(cast("Connection", conn), METRICS)
            domains_of_term = await term_domains(cast("Connection", conn))
        # REQ-1319: each metric's dimensions, from the model, against every registered metric
        # (a fact's sibling measures are never a dimension).
        models = {
            r["name"]: Metric(name=r["name"], expression=r["expression"], from_fact=r["from_fact"])
            for r in rows
        }
        rows = [r for r in rows if _sees_metric(info, r)]
        scope = catalog_scope(info)
        # REQ-1319 (amended 2026-12-04): each metric's domains, derived from the tables it reads.
        table_domains = {t["table_name"]: t["domain_id"] for t in tables}
        links = MetricLinks(scope, reader_for(info), tables, domains_of_term)
        out: list[MetricType] = []
        for r in rows:
            # REQ-1958: named only by the columns the caller is answered.
            dimensions = served_dimensions(
                metric_dimensions(models[r["name"]], tables, relationships, models.values()),
                tables,
                scope.lists_column,
            )
            metric_domains = sorted(
                derived_metric_domains(
                    r["name"], r["expression"], r["from_fact"], models, table_domains
                )
            )
            out.append(
                MetricType(
                    name=r["name"],
                    expression=r["expression"],
                    datatype=r["datatype"],
                    description=r["description"],
                    ai_context=r["ai_context"],
                    visible_to=list(r["visible_to"]) if scope.governance else None,
                    from_fact=r["from_fact"],
                    term=r["term"],  # REQ-2243
                    dimensions=dimensions,
                    domains=metric_domains,
                    owners=list(owner_fields[r["name"]].people),
                    public=r["public"],  # REQ-2319
                    # REQ-2259: what the metric's panel links to.
                    term_id=links.term_id(r["term_id"]),
                    fact_table_id=links.fact_table_id(r["from_fact"]),
                    listed_domains=links.listed_domains(metric_domains),
                    expression_parts=links.expression_parts(r["name"], r["expression"]),
                    dimension_columns=links.dimension_columns(dimensions),
                    dependent_views=links.dependent_views(r["name"]),
                )
            )
        return out

    @strawberry.field
    async def creation_requests(
        self, info: StrawberryInfo
    ) -> list[CreationRequestType]:  # REQ-434, REQ-063, REQ-1948
        """REQ-434/063: pending creation requests, for users holding a create capability.

        Each request names the right that decides it, set by its type (REQ-1327(5); the same one
        the REST approve/reject/execute routes check), and the caller sees only the requests
        whose right they hold.
        A relationship request is shown by the domains it touches instead (REQ-1948).
        """
        import json as _json

        from provisa.core.repositories import creation_request as cr_repo

        from provisa.api.admin import access_requests, improvement_requests, materialize_right
        from provisa.api.admin import relationship_approvals as rule
        from provisa.api.admin.capabilities import _identity_from_info, right_reach
        from provisa.api.admin.request_queue import deciding_right
        from provisa.api.app import state

        identity = _identity_from_info(info)
        user_id = getattr(identity, "user_id", None)
        reach = right_reach(identity, state, rule.RIGHT)

        pool = await _get_pool()
        decidable: set[int] = set()
        async with pool.acquire() as conn:
            rows = await cr_repo.list_pending(cast("Connection", conn))
            for r in rows:
                if access_requests.is_access_request(r):  # REQ-2340
                    if await access_requests.may_decide(
                        cast("Connection", conn), state, identity, r
                    ):
                        decidable.add(r["id"])
                elif improvement_requests.is_improvement(r):  # REQ-2467
                    if await improvement_requests.may_decide(
                        cast("Connection", conn), state, identity, r
                    ):
                        decidable.add(r["id"])
                elif materialize_right.is_materialize(r):  # REQ-2516
                    if (
                        await materialize_right.decision_refusal(
                            cast("Connection", conn), state, identity, r
                        )
                        is None
                    ):
                        decidable.add(r["id"])
                elif r["request_type"] != rule.REQUEST_TYPE:
                    if has_capability(info, deciding_right(r["request_type"])):
                        decidable.add(r["id"])
                # REQ-1948: a relationship request is shown to the users who can decide it and
                # to the one who made it.
                elif rule.visible_to(
                    user_id=user_id,
                    requested_by=r.get("requested_by"),
                    involved=await rule.domains_involved(cast("Connection", conn), r["payload"]),
                    reach=reach,
                ):
                    decidable.add(r["id"])
        return [
            CreationRequestType(
                id=r["id"],
                request_type=r["request_type"],
                capability=r["capability"],
                requested_by=r.get("requested_by"),
                status=r["status"],
                rejection_reason=r.get("rejection_reason"),
                payload_json=_json.dumps(r["payload"]),
            )
            for r in rows
            if r["id"] in decidable
        ]

    @strawberry.field
    async def materialize_view_becomes_request(  # REQ-2516
        self,
        info: StrawberryInfo,
        domain_id: str,
        view_sql: str | None = None,
        view_metrics: ViewMetricsInput | None = None,
        reads: list[str] | None = None,
        table_id: int | None = None,
    ) -> bool:
        """Whether the caller's save of this materialized view would wait as a request, which the
        view, entity, fact and code resolver forms say before it is made. ``reads``: the tables a
        form that writes the view's SQL itself reads. ``table_id``: the view being changed."""
        from provisa.api.admin.capabilities import _identity_from_info, require_right_in_domains
        from provisa.api.admin.materialize_right import MAY_OPEN_A_VIEW_FORM, becomes_request
        from provisa.api.app import state

        # Those who open one of the forms: a code resolver's is create_relationship's.
        require_right_in_domains(info, MAY_OPEN_A_VIEW_FORM, ())
        async with (await _get_pool()).acquire() as conn:
            return await becomes_request(
                cast("Connection", conn),
                _identity_from_info(info),
                state,
                domain_id=domain_id,
                view_sql=view_sql,
                view_metrics=view_metrics,
                reads=reads or [],
                table_id=table_id,
            )

    @strawberry.field
    def hold_on_failing_checks_source(self, info: StrawberryInfo) -> str:  # REQ-2133
        """The built-in preflight a materialized view's Hold on failing checks option applies, as a
        steward may copy it into the view's own preflight. Read on the view's edit form, gated as
        that form's other reads are: by table registration, or by authoring views (REQ-1327)."""
        if not has_capability(info, "create_view"):
            require_capability(info, "table_registration")
        from provisa.mv.hold_checks import SOURCE

        return SOURCE

    @strawberry.field
    async def schema_version(self) -> str:
        """Returns SHA256 hash of current schema state for cache validation."""
        import hashlib
        import json

        pool = await _get_pool()
        async with pool.acquire() as conn:
            _dres = await conn.execute_core(
                select(domains.c.id, domains.c.description, domains.c.graphql_alias)
                .where(domains.c.retired.is_(False))  # REQ-2248
                .order_by(domains.c.id)
            )
            domain_rows = _dres.fetchall()
            _tres = await conn.execute_core(
                select(registered_tables.c.id).order_by(registered_tables.c.id)
            )
            table_rows = _tres.fetchall()
            _rres = await conn.execute_core(
                select(relationships.c.id)
                .where(relationships.c.id.not_like("gql_auto__%"))
                .order_by(relationships.c.id)
            )
            rel_rows = _rres.fetchall()

        # Hash the schema state
        schema_data = {
            "domains": [dict(d._mapping) for d in domain_rows],
            "tables": [dict(t._mapping) for t in table_rows],
            "relationships": [dict(r._mapping) for r in rel_rows],
        }
        schema_json = json.dumps(schema_data, sort_keys=True, default=str)
        version_hash = hashlib.sha256(schema_json.encode()).hexdigest()
        return version_hash

    @strawberry.field
    async def sources(self, info: StrawberryInfo) -> list[SourceType]:  # REQ-012, REQ-013
        # Connection details go to a source_registration holder only; everyone else reads the rest.
        connection = has_capability(info, "source_registration")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _res = await conn.execute_core(
                select(sources).where(sources.c.retired.is_(False)).order_by(sources.c.id)
            )
            # REQ-1958: a source is named to its registrar, and to a caller answered a table
            # from it.
            named = None if connection else await _listed_sources(conn, catalog_scope(info))
            return [
                _source_from_row(dict(r._mapping), connection=connection)
                for r in _res.fetchall()
                if named is None or r.id in named
            ]

    @strawberry.field
    async def source(
        self, info: StrawberryInfo, id: str
    ) -> Optional[SourceType]:  # REQ-012, REQ-013
        connection = has_capability(info, "source_registration")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _res = await conn.execute_core(
                select(sources).where(sources.c.id == id, sources.c.retired.is_(False))
            )
            row = _res.fetchone()
            if row is None:
                return None
            # REQ-1958: as in `sources` — unnamed to a caller answered no table from it.
            if not connection and id not in await _listed_sources(conn, catalog_scope(info)):
                return None
            return _source_from_row(dict(row._mapping), connection=connection)

    @strawberry.field
    def govdata_subjects(self, info: StrawberryInfo) -> GovDataSubjectsType:  # REQ-540, REQ-541
        """The subjects an AskAmerica source can be given and the schemas each brings — the
        server's one statement of it (``core.models.GOVDATA_SUBJECT_SCHEMAS``)."""
        require_capability(info, "source_registration")
        from provisa.core.models import GOVDATA_LINKER_SCHEMAS
        from provisa.govdata.subjects import subject_catalog

        return GovDataSubjectsType(
            subjects=[GovDataSubjectType(**subject) for subject in subject_catalog()],
            linker_schemas=list(GOVDATA_LINKER_SCHEMAS),
        )

    @strawberry.field
    async def domains(self, info: StrawberryInfo) -> list[DomainType]:  # REQ-021, REQ-042
        # REQ-1293: the tenant plane is isolated BY SCHEMA — _get_pool() is the org-routed
        # state.model_db bound to org_<active_org_id>, so every row reachable here already
        # belongs to the active org. A second, row-level `domains.org_id = active_org_id`
        # predicate was not a narrower boundary but a broken one: schema.sql runs inside EVERY
        # org schema and stamps its seeded rows org_id='root', and create_domain never writes
        # the column at all. For an org_admin of any org but 'root' it matched zero rows and
        # the org's own domains vanished. _resolve_admin_context still runs: it raises when no
        # org is bound, which is what actually keeps one org's rows away from another.
        _resolve_admin_context(info)
        pool = await _get_pool()
        async with pool.acquire() as conn:
            _res = await conn.execute_core(
                select(domains)
                .where(domains.c.id != "", domains.c.retired.is_(False))  # REQ-2248
                .order_by(domains.c.id)
            )
            rows = [dict(r._mapping) for r in _res.fetchall()]
            # REQ-1958: the domains the caller's roles reach, and any holding a table it is
            # answered (a table reached through its own grant names its domain).
            scope = catalog_scope(info)
            holding = {d for _id, d in await _listed_tables(conn, scope)}
            # REQ-1363, REQ-2219: a domain's stewards are people whose domain_steward rows name
            # it; a row naming a domain above it covers it too -- an ancestor the caller is not
            # listed may still be stewarded.
            from provisa.entitlements.owners import DOMAINS, fields_of, holders

            own = await holders(conn, DOMAINS, exact=True)
            covering = await holders(conn, DOMAINS)
            # REQ-2219 (amended 2026-11-24): its Steward field as entered, people and roles.
            fields = await fields_of(conn, DOMAINS)
            return [
                _domain_from_row(
                    r,
                    own.get(r["id"], ()),
                    covering.get(r["id"], ()),
                    fields[r["id"]],
                )
                for r in rows
                if scope.lists_domain(r["id"], r["id"] in holding)
            ]

    @strawberry.field
    async def listed_names(self, info: StrawberryInfo) -> list[ListedNamesType]:  # REQ-2153
        """The names of the listed columns of domains the caller does not reach: each table's
        name and its listed columns' names, and nothing more. What the caller reaches is in
        ``tables``."""
        _resolve_admin_context(info)
        scope = catalog_scope(info)
        if scope.whole or scope.reach is None:
            return []  # nothing is outside the caller's reach
        pool = await _get_pool()
        async with pool.acquire() as conn:
            rows = (
                await conn.execute_core(
                    select(
                        registered_tables.c.domain_id,
                        registered_tables.c.table_name,
                        table_columns.c.column_name,
                    )
                    .select_from(
                        registered_tables.join(
                            table_columns, table_columns.c.table_id == registered_tables.c.id
                        )
                    )
                    .where(
                        table_columns.c.scope == "listed",
                        registered_tables.c.withdrawn.is_(False),  # REQ-1921
                        registered_tables.c.retired.is_(False),  # REQ-2248
                        table_columns.c.retired.is_(False),
                        registered_tables.c.domain_id.not_in(sorted(scope.reach)),
                    )
                    .order_by(
                        registered_tables.c.domain_id,
                        registered_tables.c.table_name,
                        table_columns.c.column_name,
                    )
                )
            ).fetchall()
        named: dict[tuple[str, str], list[str]] = {}
        for r in rows:
            named.setdefault((r.domain_id, r.table_name), []).append(r.column_name)
        return [
            ListedNamesType(domain_id=domain, table_name=table, column_names=columns)
            for (domain, table), columns in named.items()
        ]

    @strawberry.field
    async def data_products(self, info: StrawberryInfo) -> list[DataProductType]:  # REQ-1634
        from provisa.api.admin.capabilities import require_capability
        from provisa.core.repositories import data_product as data_product_repo

        _resolve_admin_context(info)
        require_capability(info, "data_product_read")
        from provisa.core import product_findings

        pool = await _get_pool()
        async with pool.acquire() as conn:
            conn = cast("Connection", conn)
            rows = await data_product_repo.list_all(conn)
            # REQ-1634: each product's members, from the membership relation.
            member_tables: dict[str, list[int]] = {}
            for table_id, pids in (await data_product_repo.table_memberships(conn)).items():
                for pid in pids:
                    member_tables.setdefault(pid, []).append(table_id)
            member_commands: dict[str, list[str]] = {}
            for name, pids in (await data_product_repo.command_memberships(conn)).items():
                for pid in pids:
                    member_commands.setdefault(pid, []).append(name)
            found = await product_findings.findings(
                conn, await product_findings.context(datetime.date.today())
            )
            from provisa.entitlements.owners import product_owners

            owners = await product_owners(conn)  # REQ-2219
        names = {r["id"]: r["name"] for r in rows}
        return [
            DataProductType(
                id=r["id"],
                domain_id=r["domain_id"],
                name=r["name"],
                owners=list(owners.get(r["id"], ())),
                team_role=r["team_role"],
                purpose=r["purpose"],
                limitations=r["limitations"],
                usage=r["usage"],
                version=r["version"],
                support=r["support"],
                support_contact=r["support_contact"],
                custom_properties=r["custom_properties"],
                created_at=r["created_at"].isoformat(),
                freshness=r["freshness"],  # REQ-2180
                status=r["status"],
                status_reason=r["status_reason"],
                retire_on=r["retire_on"].isoformat() if r["retire_on"] is not None else None,
                status_by=r["status_by"],
                status_at=r["status_at"].isoformat() if r["status_at"] is not None else None,
                successor_id=r["successor_id"],
                successor_name=names.get(r["successor_id"]) if r["successor_id"] else None,
                findings=len(found.get(r["id"], [])),
                table_ids=sorted(member_tables.get(r["id"], [])),
                command_names=sorted(member_commands.get(r["id"], [])),
            )
            for r in rows
        ]

    @strawberry.field
    async def data_product_findings(
        self, info: StrawberryInfo, product_id: str | None = None
    ) -> list[DataProductFindingsType]:  # REQ-2146
        """What a curator should look at in the data products, by product; one product's when
        ``product_id`` is given."""
        from provisa.api.admin.capabilities import require_capability
        from provisa.core import product_findings

        _resolve_admin_context(info)
        require_capability(info, "data_product_read")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            found = await product_findings.findings(
                cast("Connection", conn),
                await product_findings.context(datetime.date.today()),
            )
        return [
            DataProductFindingsType(
                product_id=pid,
                findings=[DataProductFindingType(**f) for f in items],
            )
            for pid, items in sorted(found.items())
            if product_id is None or pid == product_id
        ]

    @strawberry.field
    async def owner_field(
        self, info: StrawberryInfo, kind: str, object_id: str
    ) -> OwnerFieldType:  # REQ-2219
        """What an object's Owner (or a domain's Steward) field names, for the form that edits
        it: the people and the roles with Provisa-held rows naming it (amended 2026-11-23). It is
        read with the right that reads the object's owners elsewhere: a product's on its page
        (data_product_read), a domain's or relationship's in the meta views (catalog_read).
        ``kind``: data_product, domain, relationship or metric (REQ-2342)."""
        from provisa.entitlements.owners import KINDS_BY_NAME, field_of

        _resolve_admin_context(info)
        owned = KINDS_BY_NAME.get(kind)
        if owned is None:
            raise ValueError(f"no Owner field on {kind!r}: one of {sorted(KINDS_BY_NAME)}")
        require_capability(info, "data_product_read" if kind == "data_product" else "catalog_read")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            got = await field_of(cast("Connection", conn), owned, object_id)
        return OwnerFieldType(people=list(got.people), roles=list(got.roles))

    @strawberry.field
    async def resolve_owners(self, info: StrawberryInfo, refs: list[str]) -> list[UserSummaryType]:
        """Resolve owner-ish refs (DataProduct.owners, Domain.steward, Column.visible_to) to
        the individuals they grant to. Each ref is a role id (most callers) or, for Domain.steward
        (REQ-609), possibly a raw user id — role lookup is tried first, and a ref matching neither
        is echoed back bare so the UI still shows the raw id rather than nothing."""
        _resolve_admin_context(info)
        # A display name is for every org member; the user id and the e-mail address are
        # user_management's. Without that right the contact fields are null.
        contact = has_capability(info, "user_management")
        pool = await _get_pool()
        seen: dict[str, UserSummaryType] = {}
        async with pool.acquire() as conn:
            for ref in dict.fromkeys(refs):  # de-dup, preserve order
                role_row = (
                    await conn.execute_core(select(roles.c.id).where(roles.c.id == ref))
                ).fetchone()
                if role_row is not None:
                    _res = await conn.execute_core(
                        select(
                            user_role_assignments.c.user_id,
                            user_directory.c.display_name,
                            user_directory.c.email,
                        )
                        .select_from(
                            user_role_assignments.join(
                                user_directory,
                                user_directory.c.user_id == user_role_assignments.c.user_id,
                                isouter=True,
                            )
                        )
                        .where(user_role_assignments.c.role_id == ref, grant_in_force())
                        .distinct()
                    )
                    for r in _res.fetchall():
                        seen.setdefault(
                            r.user_id,
                            _owner_summary(r.user_id, r.display_name, r.email, contact=contact),
                        )
                    continue
                _res = await conn.execute_core(
                    select(
                        user_directory.c.user_id,
                        user_directory.c.display_name,
                        user_directory.c.email,
                    ).where(user_directory.c.user_id == ref)
                )
                row = _res.fetchone()
                if row is not None:
                    seen.setdefault(
                        row.user_id,
                        _owner_summary(row.user_id, row.display_name, row.email, contact=contact),
                    )
                else:
                    # A ref that matches no role and no directory entry is echoed back: it is the
                    # caller's own input, so showing it as the name discloses nothing.
                    seen.setdefault(
                        ref,
                        UserSummaryType(
                            user_id=ref if contact else None, display_name=None if contact else ref
                        ),
                    )
        return list(seen.values())

    @strawberry.field
    async def tags(self, info: StrawberryInfo) -> list[TagType]:  # REQ-1373
        from provisa.core.repositories import tag as tag_repo

        _resolve_admin_context(info)
        pool = await _get_pool()
        async with pool.acquire() as conn:
            rows = await tag_repo.list_all(cast("Connection", conn))
            # REQ-1467: one read for every tag's values, grouped here — a per-tag read would be a
            # query per row to serve a table that holds a handful of values in total.
            param_rows = await tag_repo.list_all_param_values(cast("Connection", conn))
            cited = await tag_repo.definition_citations(cast("Connection", conn))  # REQ-2208
        by_tag: dict[str, list[TagParamValueType]] = {}
        for p in param_rows:
            by_tag.setdefault(p["tag_id"], []).append(
                TagParamValueType(value=p["value"], description=p["description"])
            )
        return [
            TagType(
                id=r["id"],
                description=r["description"],
                applies_to=list(r["applies_to"] or []),
                is_system=bool(r["is_system"]),
                reason_policy=r["reason_policy"],
                expires_policy=r["expires_policy"],
                derived=bool(r["derived"]),
                param_policy=r["param_policy"],
                param_values=by_tag.get(r["id"], []),
                sensitive=bool(r["sensitive"]),
                requires_citation=bool(r["requires_citation"]),  # REQ-2208
                required=bool(r["required"]),  # REQ-2208 (THE TAGS REPORT)
                allowed_domains=list(r["allowed_domains"] or []),  # REQ-2208
                copy_to_derived=r["copy_to_derived"],  # REQ-1375
                citations=[citation_type(c) for c in cited.get(r["id"], [])],
                needs_review=any(c.needs_review for c in cited.get(r["id"], [])),
            )
            for r in rows
        ]

    @strawberry.field
    async def offered_tags(
        self, info: StrawberryInfo, target: TagTargetInput
    ) -> list[str]:  # REQ-2208 (A TAG IS OFFERED BY DOMAIN)
        """The ids of the tags the picker offers on ``target``: those that apply to its kind, are
        not derived, and are offered in its domains -- or, for an object in no domain, in one the
        caller acts in. assignTag refuses the same tags by the same rule."""
        from provisa.api.admin.capabilities import allowed_domains_request
        from provisa.api.admin.domain_guard import tag_offered, tag_target_domains
        from provisa.core.repositories import tag as tag_repo

        _resolve_admin_context(info)
        acting = allowed_domains_request(info.context["request"])
        pool = await _get_pool()
        async with pool.acquire() as conn:
            domains = await tag_target_domains(cast("Connection", conn), target)
            rows = await tag_repo.list_all(cast("Connection", conn))
        return [
            r["id"]
            for r in rows
            if target.object_type in (r["applies_to"] or [])
            and not r["derived"]
            and tag_offered(r["allowed_domains"] or [], domains, acting)
        ]

    @strawberry.field
    async def technical_scope(self, info: StrawberryInfo) -> TechnicalScopeType:  # REQ-1375
        """REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): the technical domains, built in and
        tagged, and the tables of one a person took technical off. Pickers leave the domains out
        of the ontology's pages, and a table's tags show technical through its domain.

        Answered by the domains the caller reaches, the rule tagAssignments reads the technical
        tags by (REQ-2152): a domain tagged technical, and a removal on a table, only in a domain
        the caller reaches; the built-in domains are a constant and always answered."""
        from provisa.core.ontology_exclusion import BUILT_IN_TECHNICAL_DOMAINS, technical_domains

        _resolve_admin_context(info)
        scope = catalog_scope(info)
        pool = await _get_pool()
        async with pool.acquire() as conn:
            domains = await technical_domains(cast("Connection", conn))
            removed = (
                await cast("Connection", conn).execute_core(
                    select(registered_tables.c.id, registered_tables.c.domain_id).where(
                        registered_tables.c.technical_removed
                    )
                )
            ).fetchall()
        return TechnicalScopeType(
            domains=sorted(
                d
                for d in domains
                if d in BUILT_IN_TECHNICAL_DOMAINS or scope.lists_domain(d, with_listed_table=False)
            ),
            built_in_domains=sorted(BUILT_IN_TECHNICAL_DOMAINS),
            removed_table_ids=sorted(
                r.id for r in removed if scope.lists_domain(r.domain_id, with_listed_table=False)
            ),
        )

    @strawberry.field
    async def tag_assignments(self, info: StrawberryInfo) -> list[TagAssignmentType]:  # REQ-1377
        from provisa.core.repositories import tag as tag_repo

        _resolve_admin_context(info)
        pool = await _get_pool()
        async with pool.acquire() as conn:
            # REQ-2208: the model's, and the library's on its documents and their sections.
            rows = [
                *await tag_repo.list_assignments(cast("Connection", conn)),
                *await tag_repo.list_library_assignments(cast("Connection", conn)),
            ]
            rows = await _readable_assignments(info, cast("Connection", conn), rows)
            # REQ-2208: each assignment's citations, and the tags that require one.
            cited = await tag_repo.assignment_citations(cast("Connection", conn))
            tag_rows = {t["id"]: t for t in await tag_repo.list_all(cast("Connection", conn))}

        def _cited(r: dict) -> list:
            return cited.get((r["base_tag_id"], r["object_key"]), [])

        return [
            TagAssignmentType(
                tag_id=r["tag_id"],
                object_type=r["object_type"],
                source_id=r["source_id"],
                table_id=r["table_id"],
                column_name=r["column_name"],
                relationship_id=r["relationship_id"],
                command_name=r["command_name"],
                product_id=r["product_id"],  # REQ-1634
                term_id=r["term_id"],  # REQ-2145
                document_id=r.get("document_id"),  # REQ-2208: a library tag's
                section_heading=r.get("section_heading"),
                section_page=r.get("section_page"),
                table_ref=r["table_ref"],
                reason=r["reason"],
                expires_on=r["expires_on"],
                why=r.get("why"),  # REQ-2094
                rls_rule_id=r.get("rls_rule_id"),  # REQ-2208
                role_id=r.get("role_id"),
                metric_name=r.get("metric_name"),
                agent_name=r.get("agent_name"),  # REQ-2465
                domain_id=r.get("domain_id"),  # REQ-1375 (amended 2026-12-08)
                object_key=r["object_key"],  # REQ-2208
                citations=[citation_type(c) for c in _cited(r)],
                needs_review=any(c.needs_review for c in _cited(r)),
                citation_gap=tag_repo.citation_gap(tag_rows.get(r["base_tag_id"]), _cited(r)),
            )
            for r in rows
        ]

    @strawberry.field
    async def tables(
        self, info: StrawberryInfo, include_withdrawn: bool = False
    ) -> list[RegisteredTableType]:  # REQ-016, REQ-021, REQ-042
        """The registered tables the caller is served. REQ-1921: a withdrawn one (itself or
        through its source) is left out; ``include_withdrawn`` lists it, marked withdrawn, to a
        caller who may preview it (table registration reaching its domain)."""
        with _stage(_tracer, "admin.schema_introspect"):
            from provisa.api.admin.capabilities import (
                _identity_from_info,
                _resolved_capabilities,
                no_rights_asked,
            )
            from provisa.api.app import state as _state

            identity = _identity_from_info(info)
            if no_rights_asked(info):
                user_can_deploy = True  # dev mode — no auth, allow all
            else:
                caps = _resolved_capabilities(identity, _state)
                # REQ-1337: rights only, never the platform_admin role id.
                user_can_deploy = "table_registration" in caps

            pool = await _get_pool()
            async with pool.acquire() as conn:
                _res = await conn.execute_core(
                    select(registered_tables, table_version())  # REQ-2307
                    .where(registered_tables.c.retired.is_(False))  # REQ-2248
                    .order_by(registered_tables.c.id)
                )
                rows = [dict(r._mapping) for r in _res.fetchall()]
                _ares = await conn.execute_core(
                    select(
                        registered_tables.c.source_id,
                        registered_tables.c.domain_id,
                        registered_tables.c.schema_name,
                        registered_tables.c.table_name,
                        registered_tables.c.alias,
                    ).where(registered_tables.c.source_id != DERIVED_SOURCE_ID)
                )
                all_tables = [dict(r._mapping) for r in _ares.fetchall()]
                # REQ-1958, REQ-2152: the caller is answered the tables it is served; one the last
                # schema build did not compile (saved since) is judged by its stored columns.
                scope = catalog_scope(info)
                from provisa.api.admin.withdrawn import (
                    preview_reach,
                    previews,
                    withdrawn_table_domains,
                )

                withdrawn = await withdrawn_table_domains(conn)
                reach = preview_reach(info) if include_withdrawn else frozenset()
                listed = [
                    r
                    for r in rows
                    if (scope.lists_table(r["id"]) or r["id"] not in scope.compiled)
                    and (r["domain_id"], r["table_name"]) not in SQL_CATALOG_TABLES  # REQ-2190
                    and (r["id"] not in withdrawn or previews(reach, r["domain_id"]))
                ]
                # What every listed table reads beside its row, read once for all of them.
                listing = await table_listing(conn, listed)
                from provisa.api.view_definitions import model_judge

                judge = model_judge(_state)
                answered = [
                    _trim_table(
                        scope,
                        await _fetch_table_with_columns(
                            conn, r, all_tables, user_can_deploy, listing
                        ),
                        judge,
                    )
                    for r in listed
                ]
                return [t for t in answered if scope.whole or t.columns]

    @strawberry.field
    async def join_through(
        self, info: StrawberryInfo, first_id: str, second_id: str
    ) -> Optional["JoinThroughType"]:  # REQ-1586
        """What joining the two relationships through the table they share makes, or null: they
        share no middle table, or their other ends are joined through it already."""
        from provisa.api.admin import join_through

        require_capability(info, "create_relationship")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            planned = await join_through.plan(cast("Connection", conn), first_id, second_id)
        if planned is None:
            return None
        t = planned.through
        return JoinThroughType(
            shape=t.shape,
            name=planned.named.rel_id,
            source_table=planned.source_table,
            source_column=t.source_column,
            target_table=planned.target_table,
            target_column=t.target_column,
            via_table=planned.via_table,
            via_source_column=t.via_source_column,
            via_target_column=t.via_target_column,
            attributes=list(planned.attributes),
        )

    @strawberry.field
    async def relationships(
        self, info: StrawberryInfo, include_withdrawn: bool = False
    ) -> list[RelationshipType]:  # REQ-019, REQ-020, REQ-1958
        """REQ-1921: a withdrawn relationship is left out; ``include_withdrawn`` lists it, marked
        withdrawn, to a caller who may preview its withdrawn ends (:func:`_with_withdrawn`).
        REQ-2281: the ones the entities generate are listed too, marked generated."""
        from provisa.api.admin.generated_relationships import generated_relationships

        pool = await _get_pool()
        _st = registered_tables.alias("st")
        _tt = registered_tables.alias("tt")
        # REQ-1586: the junction declaration stores the table by id; the UI reads the edge back by
        # name, so resolve it here or the row reads as FK-backed even though it is junction-backed.
        _vt = registered_tables.alias("vt")
        async with pool.acquire() as conn:
            _res = await conn.execute_core(
                select(
                    relationships,
                    _st.c.table_name.label("source_table_name"),
                    _st.c.domain_id.label("source_domain_id"),
                    _tt.c.table_name.label("target_table_name"),
                    _vt.c.table_name.label("via_table_name"),
                )
                .select_from(
                    relationships.join(_st, relationships.c.source_table_id == _st.c.id)
                    .join(_tt, relationships.c.target_table_id == _tt.c.id, isouter=True)
                    .join(_vt, relationships.c.via_table_id == _vt.c.id, isouter=True)
                )
                .where(
                    relationships.c.id.not_like("gql_auto__%"),
                    relationships.c.id.not_like("meta:%"),
                    relationships.c.retired.is_(False),  # REQ-2248
                )
                .order_by(relationships.c.id)
            )
            scope = catalog_scope(info)
            listed = [dict(r._mapping) for r in _res.fetchall()]
            listed += await generated_relationships(cast("Connection", conn))  # REQ-2281
            rows = await _with_withdrawn(conn, info, include_withdrawn, listed)
            return await _listed_relationships(conn, scope, rows)

    @strawberry.field
    async def code_resolvers(self, info: StrawberryInfo) -> list[CodeResolverType]:  # REQ-2249
        """Every code resolver set in service whose two tables the caller is served."""
        from provisa.api.admin import code_resolver
        from provisa.api.admin.read_rights import served_columns_of
        from provisa.core.repositories import table as table_repo

        scope = catalog_scope(info)
        pool = await _get_pool()
        async with pool.acquire() as raw:
            conn = cast("Connection", raw)
            out: list[CodeResolverType] = []
            for found in await code_resolver.listed(conn):
                served = True
                for name in (found["source_table"], found["target_table"]):
                    row = await table_repo.find_by_table_name(conn, name)
                    assert row is not None  # read back from the set's own relationships
                    columns = await served_columns_of(conn, scope, row["id"])
                    served = served and (columns is None or bool(columns))
                if served:
                    out.append(CodeResolverType(**found))
            return out

    @strawberry.field
    async def code_resolver_incremental(
        self, info: StrawberryInfo, resolver: str, id: str
    ) -> IncrementalOptionType:  # REQ-2249
        """Whether a code resolver set ``id`` over ``resolver`` may keep its matches incrementally
        (its form disables the setting with the reason when not)."""
        from provisa.api.admin import code_resolver

        # Asked by the form that saves a set, which registers its bridge.
        require_capability(info, "table_registration")
        return await code_resolver.incremental_option(resolver, id)

    @strawberry.field
    async def all_relationships(
        self, info: StrawberryInfo, include_withdrawn: bool = False
    ) -> list[RelationshipType]:  # REQ-019, REQ-020, REQ-1958
        """All relationships including system-generated meta:% entries (used by ERD). REQ-1921:
        a withdrawn one is left out; ``include_withdrawn`` lists it, marked withdrawn, to a caller
        who may preview its withdrawn ends (:func:`_with_withdrawn`). REQ-2281: the ones the
        entities generate are listed too, marked generated."""
        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await erd_relationships(conn, info, include_withdrawn)

    @strawberry.field
    async def roles(
        self, info: StrawberryInfo
    ) -> list[RoleType]:  # REQ-042, REQ-059, REQ-060, REQ-215
        active_org_id = _resolve_admin_context(info)
        pool = await _get_pool()
        async with pool.acquire() as conn:
            # The acting org's roles and the system roles, for every caller: no right widens this
            # to another org's rows, which is what GET /admin/roles answers too.
            _res = await conn.execute_core(
                select(roles)
                .where(or_(roles.c.org_id.is_(None), roles.c.org_id == active_org_id))
                .order_by(roles.c.id)
            )
            request = info.context["request"]
            identity = getattr(request.state, "identity", None)
            full = role_definitions_visible(request, getattr(identity, "roles", []))
            rows = [dict(r._mapping) for r in _res.fetchall()]
            # REQ-2188: what it holds includes the RW data_product_owner gives it, which it does
            # not store.
            owned = with_owner_grant(rows)
            held = held_by_role(
                owned, domain_tree.parent_map(await domain_repo.list_all(cast("Connection", conn)))
            )
            return [_role_from_row(r, detail=full(r["id"]), effective=held[r["id"]]) for r in rows]

    @strawberry.field
    async def rls_rules(
        self, info: StrawberryInfo
    ) -> list[RLSRuleType]:  # REQ-041, REQ-402, REQ-686
        require_capability(info, "access_config")
        pool = await _get_pool()
        async with pool.acquire() as conn:
            rows = await rls_repo.list_all(conn)  # repo decrypts filter_expr at the boundary
            return [_rls_from_row(r) for r in rows]

    @strawberry.field
    async def available_schemas(self, info: StrawberryInfo, source_id: str) -> list[str]:
        """List schemas available in a source."""
        require_capability(info, "table_registration")
        from provisa.api.app import state
        from provisa.api.admin.introspect import is_provisa_internal, native_schemas

        source_type = state.source_types.get(source_id, "")
        if source_type == "openapi":
            await _ensure_openapi_spec(source_id)
        pool = await _get_pool()
        result = None
        if not await _engine_lists(state, source_id, source_type):
            async with pool.acquire() as config_conn:
                result = await native_schemas(
                    source_id,
                    source_type,
                    state.source_pools.now("the Sources page lists schemas"),
                    config_conn,
                )
        if result is not None:
            return [s for s in result if not is_provisa_internal(s)]
        # native_schemas returns None only for the engine-backed connector sources that have no
        # cheaper direct pool path. Use the engine for those — reach is the engine's OWN connector
        # registry (REQ-947), not a parallel map: unreachable ⇒ no engine schemas.
        if not state.federation_engine.engine.reachable(source_type):
            return []
        # REQ-1912: the engine lists only a source it holds a live attach of.
        await _require_live_attach(source_id, "schemas")
        # REQ-1673: a native engine attaches a source only when a table on it is registered, so
        # its catalog does not exist yet at this point; the seam attaches the raw source and lists it.
        src = await _source_for_introspection(source_id)
        if src is not None:
            # REQ-1695: the source's password is a reference into the ORG's vault, so the seam runs
            # inside that vault's binding. ``to_thread`` copies the context, so the resolution that
            # happens on the worker thread reads the same binding established here.
            async with _bound_to_request_org():
                seam = await asyncio.to_thread(state.federation_engine.introspect_schemas, src)
            if seam is not None:
                return [s for s in seam if not is_provisa_internal(s)]
        catalog = state.catalog_for(source_id)
        schemas: list[str] = []
        with discovery_fallback(f"engine schemata for {source_id!r}"):
            res = await run_admin_catalog_sql(
                state,
                state.federation_engine,
                f'SELECT schema_name FROM "{catalog}".information_schema.schemata '
                f"ORDER BY schema_name",
                "source catalog",
            )
            schemas = [
                row[0].lower() for row in res.rows if not is_provisa_internal(row[0].lower())
            ]
        return schemas

    @strawberry.field
    async def available_tables(
        self, info: StrawberryInfo, source_id: str, schema_name: str = "public"
    ) -> list[AvailableTableType]:
        """List tables available in a source, using native introspection first.

        Returns table names with comments from the physical database.
        Filters out Provisa admin/platform tables.
        For OpenAPI sources, returns GET operations whose response is array or pagination wrapper.
        For GraphQL sources, returns every table the schema maps to, by its registered name.
        For gRPC sources, returns one table per query method of the proto, by its registered name.
        """
        require_capability(info, "table_registration")
        return await offered_tables(source_id, schema_name)

    @strawberry.field
    async def file_glob_preview(
        self,
        info: StrawberryInfo,
        source_id: str,
        glob: Optional[str] = None,
        tables: Optional[list[str]] = None,
    ) -> FileGlobPreviewType:  # REQ-788
        """One table over many files of a files source, before it is registered: a typed
        ``glob`` (``tables`` names the listed tables the files are), or the glob derived from the
        listed ``tables`` picked; the files it reads, the columns they share and the files that
        differ. Reads only; registration checks the same again when the table is saved."""
        require_capability(info, "table_registration")
        from provisa.api.admin._file_glob import file_glob_preview, source_files_path

        pool = await _get_pool()
        async with pool.acquire() as config_conn, _bound_to_request_org():
            path, storage_options = await source_files_path(config_conn, source_id)
        # A glob that cannot be read, or picked tables no glob covers, is the query's error.
        out = await asyncio.to_thread(
            file_glob_preview, path, glob or None, tables, storage_options
        )
        return FileGlobPreviewType(
            glob=out["glob"],
            files=[CombinedFileType(**f) for f in out["files"]],
            shared_columns=out["shared_columns"],
            differing=[FileColumnsDifferType(**d) for d in out["differing"]],
            extra_files=out["extra_files"],
            unmatched_tables=out["unmatched_tables"],
            reference_table=out["reference_table"],
        )

    @strawberry.field
    async def crawl_source(
        self,
        info: StrawberryInfo,
        path: str,
        depth: Optional[int] = None,
        pattern: Optional[str] = None,
        recursive: bool = True,
        simple_links: bool = True,
        same_domain: bool = True,
        exclude_pattern: Optional[str] = None,
        database: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        mapping_json: Optional[str] = None,
    ) -> CrawlResultType:  # REQ-1785, REQ-2280
        """Preview a file-connector crawl before a source is created/registered.

        Wraps ``provisa.file_source.crawler.crawl_directory``. The three HTTP-only
        settings (``simple_links``, ``same_domain``, ``exclude_pattern``) are ignored
        for local/S3/FTP/SFTP roots. Replaces the REST-only ``POST /admin/sources/crawl``
        endpoint (crawl_router.py), which has no frontend consumer, for GraphQL-schema
        consistency with every other admin operation. A onedrive:// or gdrive:// path signs in
        with the source's fields as the source will hold them (``database``, ``username``,
        ``password``, ``mapping_json``; secrets as typed or vault references), REQ-2280.
        """
        require_capability(info, "source_registration")
        import json as _json

        from provisa.file_source.cloud_drive import drive_storage_options
        from provisa.file_source.crawler import crawl_directory

        async with _bound_to_request_org():
            storage_options = drive_storage_options(
                {
                    "id": "crawl preview",
                    "path": path,
                    "database": database,
                    "username": username,
                    "password": password,
                    "mapping": _json.loads(mapping_json or "{}"),
                }
            )
        discovered = crawl_directory(
            path,
            depth,
            pattern=pattern,
            recursive=recursive,
            simple_links=simple_links,
            same_domain=same_domain,
            exclude_pattern=exclude_pattern,
            storage_options=storage_options,
        )
        total_tables = sum(len(entry["tables"]) for entry in discovered)
        return CrawlResultType(
            path=path,
            total_files=len(discovered),
            total_tables=total_tables,
            discovered=[
                CrawledFileType(
                    name=entry["name"],
                    path=entry["path"],
                    type=entry["type"],
                    tables=[
                        CrawledTableType(
                            name=tbl["name"],
                            columns=[
                                CrawledColumnType(
                                    name=col["name"],
                                    type=col["type"],
                                    nullable=col.get("nullable", True),
                                )
                                for col in tbl["columns"]
                            ],
                        )
                        for tbl in entry["tables"]
                    ],
                )
                for entry in discovered
            ],
        )

    @strawberry.field
    async def kaggle_token_valid(self, info: StrawberryInfo, token: str) -> bool:  # REQ-1783
        """Live check for the Kaggle source form's token-entry step: True only when the token
        authenticates against the real Kaggle API. Backs the token-gate that unlocks the dataset
        picker step, and re-editing an existing source whose token has since expired/revoked."""
        require_capability(info, "source_registration")
        from provisa.core.secrets import resolve_secrets
        from provisa.kaggle.client import validate_token

        # The token as typed: a value, or a reference resolved in the org's vault.
        async with _bound_to_request_org():
            resolved = resolve_secrets(token, credential=True)
        return await validate_token(resolved)

    @strawberry.field
    async def kaggle_datasets(  # REQ-1783
        self, info: StrawberryInfo, token: str, query: str = "", page: int = 1
    ) -> list[KaggleDatasetType]:
        """Live search over Kaggle's full public dataset catalog (wraps datasets/list) — backs
        the token-gated picker step. Deliberately NOT available_schemas/available_tables: those
        assume a fixed catalog belonging to an already-registered source; here there is no source
        yet and the catalog is Kaggle's entire public listing, searched by free text."""
        require_capability(info, "source_registration")
        from provisa.core.secrets import resolve_secrets
        from provisa.kaggle.client import search_datasets

        async with _bound_to_request_org():
            resolved = resolve_secrets(token, credential=True)
        results = await search_datasets(resolved, query=query, page=page)
        return [
            KaggleDatasetType(
                ref=d.get("ref", ""),
                title=d.get("title", d.get("ref", "")),
                subtitle=d.get("subtitle") or d.get("description") or "",
            )
            for d in results
        ]

    @strawberry.field
    async def available_functions(
        self, info: StrawberryInfo, source_id: str, schema_name: str = "openapi"
    ) -> list[AvailableTableType]:
        """What a source offers to be registered as commands one at a time. A remote source
        offers write operations (REQ-1924): an OpenAPI source's operations that are not GETs, a
        remote GraphQL source's mutations, a gRPC source's mutation methods. An OpenAPI source
        also offers each GET whose response declares no row schema. A database source
        offers the routines of ``schema_name`` (REQ-887), each with its read/write kind and the
        values its OUT and INOUT parameters answer. A code
        source offers its ``@columns`` functions (REQ-2131) and its ``@command`` and ``@query``
        functions (REQ-2226) under schema ``code``. Listing
        them registers none: registration is the steward's curation step."""
        require_capability(info, "table_registration")
        from provisa.api.app import state
        from provisa.executor.source_operation import OPERATION_SCHEMA, offered_operations

        source_type = (getattr(state, "source_types", None) or {}).get(source_id, "")
        from provisa.codesource.source import CODE_SOURCE_TYPES

        if source_type in CODE_SOURCE_TYPES:
            # REQ-2131: a code source offers its @columns functions, each a batch column transform.
            from provisa.codesource.columns import SCHEMA, offered
            from provisa.codesource.commands import offered as offered_commands

            if schema_name != SCHEMA:
                return []
            return [
                AvailableTableType(name=name, comment=comment)
                for name, comment in [
                    *await offered(state, source_id),
                    *await offered_commands(state, source_id),
                ]
            ]
        operation_schema = OPERATION_SCHEMA.get(source_type)
        if operation_schema is None:
            from provisa.api.admin.introspect import native_routines

            routines = await native_routines(
                source_id,
                source_type,
                schema_name,
                state.source_pools.now("the Sources page lists routines"),
            )
            # None: this source type has no routine catalog to read, so it offers no routines.
            # REQ-2230: a Snowflake source also offers what can be run on the schema's Dynamic
            # Tables and Tasks. REQ-2275: a Spark source, the schema's procedures and what can be
            # run on its Delta and Iceberg tables.
            return [
                *(
                    AvailableTableType(
                        name=r.routine_name,
                        comment=" — ".join(p for p in (r.kind, r.description) if p),
                        outputs=[RoutineOutputType(name=o.name, type=o.type) for o in r.outputs],
                        gives_values=r.gives_values,
                    )
                    for r in routines or []
                ),
                *(
                    AvailableTableType(name=op.name, comment=op.comment)
                    for op in await offered_operations(state, source_id, schema_name) or []
                ),
            ]
        if operation_schema != schema_name:
            return []
        if source_type == "openapi":
            await _ensure_openapi_spec(source_id)
        offered = await offered_operations(state, source_id)
        return [
            # REQ-1986: a read of the source (one with a table) is named as its operation.
            AvailableTableType(name=op.name, comment=op.comment, source_read=op.table is not None)
            for op in offered or []
        ]

    @strawberry.field
    async def available_columns(
        self, info: StrawberryInfo, source_id: str, schema_name: str, table_name: str
    ) -> list[str]:
        """List the column names of a table in a source: the names of
        ``available_columns_metadata``, through the one resolver — the source's own driver or
        reader first, the engine's catalog only for a source it holds a live attach of
        (REQ-1912)."""
        require_capability(info, "table_registration")
        columns = await resolve_available_columns_metadata(source_id, schema_name, table_name)
        await _remember_selected_columns(source_id, schema_name, table_name, columns)
        return [c.name for c in columns]

    @strawberry.field
    async def available_columns_metadata(
        self, info: StrawberryInfo, source_id: str, schema_name: str, table_name: str
    ) -> list[AvailableColumnType]:
        """List columns with data types and comments from the physical database.

        For OpenAPI sources: derives columns from the operation's response schema + params.
        """
        require_capability(info, "table_registration")
        columns = await resolve_available_columns_metadata(source_id, schema_name, table_name)
        await _remember_selected_columns(source_id, schema_name, table_name, columns)
        from provisa.core.ir_types import base_type, subtype_named

        for column in columns:
            # REQ-2171: a subtype is offered as its base carrying the subtype.
            named = subtype_named(column.data_type) if column.data_type else None
            if named is not None:
                column.data_type, column.subtype = base_type(column.data_type), named
        return columns

    @strawberry.field
    async def copied_tags(  # REQ-1375 (amended 2026-12-30)
        self, info: StrawberryInfo, input: TableInput
    ) -> list[CopiedTagType]:
        """The tags saving ``input`` would copy to its derived columns, each with the columns it
        would be copied from: what a table's or a view's form shows before it is saved. The save
        leaves off those its ``declinedTags`` names."""
        from provisa.api.admin.capabilities import require_right_in_domains
        from provisa.api.admin.materialize_right import MAY_ASK_FOR_A_VIEW
        from provisa.api.admin.schema_mutation_ops import copied_tags

        # Asked before the store is read: a table's own right is among them. Which one this save
        # needs, and in which domain, copied_tags asks once it has what is stored.
        require_right_in_domains(info, MAY_ASK_FOR_A_VIEW, ())
        return await copied_tags(info, input)

    @strawberry.field
    async def text_proposal(  # REQ-2282
        self,
        info: StrawberryInfo,
        source_id: str,
        schema_name: str,
        table_name: str,
        key: Optional[list[str]] = None,
    ) -> TextProposalType:
        """Which columns of a table not yet registered read as prose, each with its reason, from
        one read of its first rows; and the key and the last-modified time the sample suggests.
        ``key`` is the key the registration declares, where the source declares none."""
        require_capability(info, "table_registration")
        from provisa.api.admin._text_proposal import text_proposal
        from provisa.api.admin.describe_subject import require_source_readable

        require_source_readable(info, source_id)
        return await text_proposal(source_id, schema_name, table_name, key)

    @strawberry.field
    async def embedding_estimate(  # REQ-2282
        self,
        info: StrawberryInfo,
        source_id: str,
        schema_name: str,
        table_name: str,
        columns: list[str],
    ) -> EmbeddingEstimateType:
        """How many texts ``columns`` of a table would have embedded, at what rate and price, and
        the embedding service they go to (amended 2026-12-12, ESTIMATE)."""
        require_capability(info, "table_registration")
        from provisa.api.admin._embedding_estimate import embedding_estimate
        from provisa.api.admin.describe_subject import require_source_readable

        require_source_readable(info, source_id)
        return await embedding_estimate(source_id, schema_name, table_name, columns)

    @strawberry.field
    async def table_access(
        self, info: StrawberryInfo, table_id: int, role: str
    ) -> TableAccessType:  # REQ-2234
        """How ``role`` reaches a registered table: each access method, ready to copy."""
        require_capability(info, "table_registration")
        from provisa.api.admin._table_access import table_access
        from provisa.api.admin.capabilities import require_inspectable_role
        from provisa.api.app import state
        from provisa.api.metadata_export.publishing import serving_endpoints
        from provisa.core.request_context import require_current_org
        from provisa.security.meta_role import ensure_meta_role, refuse_named_meta_role

        # REQ-1620: the role may be the set the person acts as ("Role: All"), served as its
        # meta-role, as compileQuery reads it.
        named = sorted({r.strip() for r in role.split(",") if r.strip()})
        refuse_named_meta_role(named)
        for role_name in named:
            require_inspectable_role(info, role_name)
        role_id = named[0] if len(named) == 1 else ensure_meta_role(state, named)
        base_url = state.config.mail.base_url if state.config else None
        endpoints = serving_endpoints(state, require_current_org(), base_url)
        return await table_access(state, role_id, table_id, endpoints)

    @strawberry.field
    async def sample_openapi_columns(
        self, info: StrawberryInfo, source_id: str, table_name: str, params: JsonScalar
    ) -> list[AvailableColumnType]:
        """Columns suggested from one sample answer of an OpenAPI table whose operation declares
        no response schema (REQ-1924): suggestions only, nothing stored."""
        require_capability(info, "table_registration")
        from provisa.api.admin._openapi_sample import sample_columns
        from provisa.api.app import state

        suggested = await sample_columns(state, source_id, table_name, dict(params or {}))
        return [AvailableColumnType(name=n, data_type=t, comment=None) for n, t in suggested]

    @strawberry.field
    async def servicenow_apis(self, info: StrawberryInfo, source_id: str) -> list[InstanceApiType]:
        """The APIs a ServiceNow source's instance publishes, each marked when its companion
        OpenAPI source offers it (REQ-1954)."""
        require_capability(info, "source_registration")
        from provisa.api.admin._servicenow_companion import instance_apis

        apis, kept = await instance_apis(source_id)
        added = {(a["namespace"], a["name"]) for a in kept.get("apis", [])}
        return [
            InstanceApiType(
                namespace=a.namespace,
                name=a.name,
                route=a.route,
                description=a.description,
                scripted=a.scripted,
                added=(a.namespace, a.name) in added,
            )
            for a in apis
        ]

    @strawberry.field
    async def servicenow_import_sets(
        self, info: StrawberryInfo, source_id: str
    ) -> list[CompanionImportSetType]:
        """The import sets added to a ServiceNow source's companion (REQ-1954)."""
        require_capability(info, "source_registration")
        from provisa.api.admin._servicenow_companion import _held

        kept = await _held(source_id)
        return [
            CompanionImportSetType(staging=s["staging"], table=s["table"])
            for s in kept.get("import_sets", [])
        ]

    @strawberry.field
    async def available_import_sets(
        self, info: StrawberryInfo, source_id: str, schema_name: str, table_name: str
    ) -> list[ImportSetType]:
        """The import sets a ServiceNow table may be bound to (REQ-1954): those of the instance's
        active transform maps that write into it. A table of no other source has any."""
        require_capability(info, "table_registration")
        from provisa.api.admin.introspect import _adapter_bound, _adapter_source
        from provisa.federation.pgwire_replica import servicenow_transform_maps

        source = await _adapter_source(source_id)
        if source.type.value != "servicenow":
            return []
        async with _adapter_bound():
            maps = await servicenow_transform_maps(source, schema_name.strip().lower(), table_name)
        return [ImportSetType(name=name, import_set=staging) for name, staging in maps]

    @strawberry.field
    async def suggest_table_alias(
        self, info: StrawberryInfo, table_name: str, domain_id: str, source_id: str
    ) -> str:
        """The alias to use when registering ``table_name`` in ``domain_id`` from ``source_id``:
        the naming authority's suggestion (REQ-2361, REQ-194: naming.suggest_table_alias), asked
        with the names other sources' tables already hold in the domain.

        REQ-1831: the alias is a SQL-plane identifier, so the acting org's SQL convention names it
        (as register_table's own auto-gen does), never a source's GraphQL convention.
        """
        require_capability(info, "table_registration")
        from provisa.compiler import naming

        pool = await _get_pool()
        held = select(
            func.coalesce(registered_tables.c.alias, registered_tables.c.table_name)
        ).where(
            registered_tables.c.domain_id == domain_id,
            registered_tables.c.source_id != source_id,
        )
        async with pool.acquire() as conn:
            taken = {row[0] for row in (await conn.execute_core(held)).fetchall()}
        return naming.suggest_table_alias(
            table_name, source_id, taken.__contains__, naming.active_sql_convention()
        )

    # REQ-2361, REQ-194 (NAME SUGGESTIONS COME FROM THE AUTHORITY): every name suggested before an
    # object is saved is the naming authority's, under the acting org's convention.

    @strawberry.field
    def suggest_reverse_rel_alias(
        self,
        info: StrawberryInfo,
        graphql_alias: Optional[str] = None,
        cypher_alias: Optional[str] = None,
    ) -> ReverseAliasSuggestionType:
        """The GraphQL and Cypher aliases suggested for the reverse of a relationship with these
        aliases, the GraphQL one under the org's GraphQL convention."""
        require_capability(info, "create_relationship")
        from provisa.compiler import naming

        gql, cql = naming.suggest_reverse_rel_alias(
            graphql_alias, cypher_alias, naming.active_gql_convention()
        )
        return ReverseAliasSuggestionType(graphql_alias=gql, cypher_alias=cql)

    @strawberry.field
    def suggest_column_aliases(
        self, info: StrawberryInfo, columns: list[str]
    ) -> list[Optional[str]]:
        """The alias suggested for each newly registered column, in order: None where the column
        is already named so (naming.suggest_column_alias)."""
        require_capability(info, "table_registration")
        from provisa.compiler import naming

        return [naming.suggest_column_alias(c) for c in columns]

    @strawberry.field
    def suggest_metric_name(self, info: StrawberryInfo, fact: str, column: str, agg: str) -> str:
        """The governed metric name proposed for an aggregate of a fact's measure."""
        require_capability(info, "table_registration")
        from provisa.compiler import naming

        return naming.suggest_metric_name(fact, column, agg)

    @strawberry.field
    def suggest_junction_name(self, info: StrawberryInfo, left_table: str, right_table: str) -> str:
        """The junction table name proposed for linking two tables."""
        require_capability(info, "table_registration")
        from provisa.compiler import naming

        return naming.suggest_junction_name(left_table, right_table)

    # ── Admin: Materialized Views ──

    @strawberry.field
    def naming_conventions(self) -> list[str]:  # REQ-416
        """The naming conventions the server takes for a table, a source or the deployment: the
        one list the admin offers."""
        from provisa.compiler.naming import PRESET_CONVENTIONS

        return list(PRESET_CONVENTIONS)

    @strawberry.field
    async def mv_list(self, info: StrawberryInfo) -> list[MVType]:
        """List all materialized views with status."""
        _require_materialized_read(info)
        from provisa.api.app import state
        from provisa.federation.query_residency import home_view_builds
        from provisa.mv.bitemporal_capture import logged_table_id

        names = {row["id"]: row["table_name"] for row in state.tables}
        read = _mvs_read(state, catalog_scope(info))
        builds = {
            mv.id: {
                "status": mv.status.value,
                "last_refresh_at": mv.last_refresh_at,
                "row_count": mv.row_count,
                "last_error": mv.last_error,
            }
            for mv in read
        }
        # REQ-1921: a view another region keeps is built there alone: its build is that region's.
        builds.update(await home_view_builds(state, read))

        return [
            MVType(
                id=mv.id,
                source_tables=mv.source_tables,
                target_table=mv.target_table or "",
                refresh_interval=mv.refresh_interval,
                enabled=mv.enabled,
                allowed_lateness=mv.allowed_lateness,
                version_log_of=(None if (tid := logged_table_id(mv.id)) is None else names[tid]),
                **builds[mv.id],
            )
            for mv in read
        ]

    @strawberry.field
    async def refresh_policy_preview(  # REQ-1143
        self,
        info: StrawberryInfo,
        source_id: str,
        domain_id: str,
        schema_name: str,
        table_name: str,
        cache_ttl: Optional[int] = None,
        replicate: Optional[int] = None,
        load_protected: Optional[bool] = None,
        off_peak_window: Optional[str] = None,
        off_peak_tz: Optional[str] = None,
        change_signal: Optional[str] = None,
    ) -> Optional[RefreshPolicySummaryType]:
        """Preview the effective refresh/serving summary for DRAFT table knobs (REQ-1143).

        Same server-side derivation as ``RegisteredTableType.refresh_policy_summary``, but the knob
        values come from the in-flight editor form instead of the persisted row — so the top-of-form
        summary updates as fields change, without persisting or re-deriving the tree in the client.
        Returns None during startup (engine not yet connected)."""
        require_capability(info, "table_registration")
        from provisa.api.admin._refresh_summary import preview_table_policy

        return await preview_table_policy(
            source_id=source_id,
            domain_id=domain_id,
            schema_name=schema_name,
            table_name=table_name,
            cache_ttl=cache_ttl,
            replicate=replicate,
            load_protected=load_protected,
            off_peak_window=off_peak_window,
            off_peak_tz=off_peak_tz,
            change_signal=change_signal,
        )

    # ── Admin: Register Table on a neo4j source (REQ-1670) ──

    @strawberry.field
    async def neo4j_preview(
        self, info: StrawberryInfo, source_id: str, cypher: str
    ) -> QueryPreviewType:
        """Preview a Cypher projection on a neo4j source: up to five rows and the column types the
        registration will carry. Failures come back as ``error`` — half-written Cypher is the normal
        state of the field the operator is typing into."""
        require_capability(info, "table_registration")
        from provisa.api.admin._neo4j_registration import preview_neo4j

        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await preview_neo4j(cast("Connection", conn), source_id, cypher)

    @strawberry.field
    async def sparql_preview(
        self, info: StrawberryInfo, source_id: str, query: str
    ) -> QueryPreviewType:
        """Preview a SPARQL SELECT on a sparql source: up to five rows and the columns the
        registration will carry (every binding is text). Failures come back as ``error``."""
        require_capability(info, "table_registration")
        from provisa.api.admin._query_api_registration import preview_sparql

        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await preview_sparql(cast("Connection", conn), source_id, query)

    @strawberry.field
    async def mongo_pipeline_preview(
        self,
        info: StrawberryInfo,
        source_id: str,
        native_query: str,
        arguments: JsonScalar,
    ) -> QueryPreviewType:
        """REQ-1980: preview a native query on a MongoDB source with sample arguments (a list of
        ``{name, dataType, value}``): up to five documents and the columns they suggest. Failures
        come back as ``error``."""
        require_capability(info, "table_registration")
        from provisa.api.admin._query_api_registration import preview_pipeline

        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await preview_pipeline(
                cast("Connection", conn),
                source_id,
                native_query,
                cast("list[dict]", arguments or []),  # the JSON list of {name, dataType, value}
            )

    @strawberry.field
    async def es_search_preview(
        self,
        info: StrawberryInfo,
        source_id: str,
        native_query: str,
        arguments: JsonScalar,
    ) -> QueryPreviewType:
        """REQ-2017: preview a native search on an Elasticsearch source with sample arguments (a
        list of ``{name, dataType, value}``): up to five rows and the columns they suggest.
        Failures come back as ``error``."""
        require_capability(info, "table_registration")
        from provisa.api.admin._query_api_registration import preview_es_search

        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await preview_es_search(
                cast("Connection", conn),
                source_id,
                native_query,
                cast("list[dict]", arguments or []),  # the JSON list of {name, dataType, value}
            )

    @strawberry.field
    async def qdrant_search_preview(
        self,
        info: StrawberryInfo,
        source_id: str,
        native_query: str,
        arguments: JsonScalar,
    ) -> QueryPreviewType:
        """REQ-1983: preview a Qdrant search with sample arguments (a list of ``{name, dataType,
        value}``): up to five points and the columns they suggest. Failures come back as
        ``error``."""
        require_capability(info, "table_registration")
        from provisa.api.admin._query_api_registration import preview_qdrant_search

        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await preview_qdrant_search(
                cast("Connection", conn),
                source_id,
                native_query,
                cast("list[dict]", arguments or []),  # the JSON list of {name, dataType, value}
            )

    @strawberry.field
    async def qdrant_vectors(
        self, info: StrawberryInfo, source_id: str, collection: str
    ) -> list[QdrantVectorType]:
        """REQ-1983: a collection's vectors -- name (the unnamed one is ""), size and distance --
        for a search's form: what ``using`` names, how long a query is, what its score means."""
        require_capability(info, "table_registration")
        from provisa.api.app import state
        from provisa.qdrant import introspect as _qdrant

        found = await _qdrant.vectors(state, source_id, collection)
        from provisa.api.mcp.tools import effective_config

        cfg = await effective_config(state)
        registered = [
            vm if isinstance(vm, dict) else vars(vm) for vm in cfg.get("vector_models") or []
        ]
        return [
            QdrantVectorType(
                **v,
                models=sorted(
                    m["id"]
                    for m in registered
                    if m.get("enabled", True) and int(m["dimensions"]) == v["size"]
                ),
            )
            for v in found or []
        ]

    @strawberry.field
    async def cosmos_query_preview(
        self,
        info: StrawberryInfo,
        source_id: str,
        native_query: str,
        arguments: JsonScalar,
    ) -> QueryPreviewType:
        """REQ-1982: preview a Cosmos DB query table's query with sample arguments (a list of
        ``{name, dataType, value}``): up to five documents and the columns they suggest. Failures
        come back as ``error``."""
        require_capability(info, "table_registration")
        from provisa.api.admin._query_api_registration import preview_cosmos_query

        pool = await _get_pool()
        async with pool.acquire() as conn:
            return await preview_cosmos_query(
                cast("Connection", conn),
                source_id,
                native_query,
                cast("list[dict]", arguments or []),  # the JSON list of {name, dataType, value}
            )

    # ── Admin: Data-quality contracts (REQ-1443) ──

    @strawberry.field
    async def dq_contract_parse(self, checker: str, contract_text: str) -> DqContractType:
        """Parse raw contract text into the builder panel's editable rows (REQ-1443 clause 7).

        The raw editor is the source of truth, so this is a READ of it: the panel calls this on every
        edit and rebuilds its rows from what the text actually says. A parse failure comes back as
        ``error`` rather than as a GraphQL error, because half-written text is the normal state of a
        field the operator is typing into."""
        from provisa.api.admin._dq_resolvers import parse_contract

        parsed = parse_contract(checker, contract_text)
        return DqContractType(
            dataset=parsed["dataset"],
            checker=parsed["checker"],
            checks=[DqCheckType(**c) for c in parsed["checks"]],
            error=parsed["error"],
        )

    @strawberry.field
    async def dq_check_catalog(
        self, info: StrawberryInfo, checker: str, dataset: str
    ) -> DqCheckCatalogType:
        """The checks ``checker`` offers, scoped to the columns of ``dataset`` (REQ-1443 clause 7).

        The picker is scoped by the CONTRACT's dataset rather than by a table handed to the panel:
        the dataset identifier is what the scan observes, so resolving it here offers checks against
        the columns the checker will really see, through the same resolution the registration uses.
        """
        require_capability(info, "table_registration")
        from provisa.api.admin._dq_resolvers import check_catalog_for

        pool = await _get_pool()
        async with pool.acquire() as conn:
            result = await check_catalog_for(
                cast("Connection", conn),
                checker=checker,
                dataset=dataset,
                scope=catalog_scope(info),
            )
        return DqCheckCatalogType(
            dataset_checks=[_dq_kind(k) for k in result["dataset_checks"]],
            columns=[
                DqCheckColumnType(
                    name=c["name"],
                    data_type=c["data_type"],
                    checks=[_dq_kind(k) for k in c["checks"]],
                )
                for c in result["columns"]
            ],
            error=result["error"],
        )

    @strawberry.field
    async def dq_check_definition(
        self, info: StrawberryInfo, checker: str, check: DqCheckBuildInput
    ) -> DqCheckDefinitionType:
        """One check's text from the panel's editors (REQ-1443 clause 7).

        Server-side for the same reason the whole contract's serialization is: the dialect has one
        implementation, so a builder-made check and a hand-typed one are the same object."""
        require_capability(info, "table_registration")
        from provisa.api.admin._dq_resolvers import build_check

        built = build_check(
            checker,
            {
                "check_type": check.check_type,
                "column_name": check.column_name,
                "params": check.params,
                "comparator": check.comparator,
                "threshold_value": check.threshold_value,
                "metric": check.metric,
                "unit": check.unit,
                "level": check.level,
            },
        )
        return DqCheckDefinitionType(definition=built["definition"], error=built["error"])

    @strawberry.field
    async def dq_contract_build(
        self, info: StrawberryInfo, checker: str, dataset: str, checks: list[DqCheckInput]
    ) -> DqContractTextType:
        """Serialize edited check rows back into contract text (REQ-1443 clause 7).

        The inverse of :meth:`dq_contract_parse`, and deliberately server-side: the soda and GX
        dialects have exactly one implementation, so the panel cannot emit a shape the checker
        refuses to run."""
        require_capability(info, "table_registration")
        from provisa.api.admin._dq_resolvers import serialize_contract

        built = serialize_contract(
            checker,
            dataset,
            [
                {
                    "column_name": c.column_name,
                    "check_type": c.check_type,
                    "definition": c.definition,
                    "extra": c.extra,
                }
                for c in checks
            ],
        )
        return DqContractTextType(text=built["text"], error=built["error"])

    # ── Admin: Cache Stats ──

    @strawberry.field
    async def cache_stats(self, info: StrawberryInfo) -> CacheStatsType:
        """Return cache statistics."""
        require_capability(info, "observability")
        from provisa.api.app import state
        from provisa.cache import room
        from provisa.cache.store import RedisCacheStore

        store = state.response_cache_store
        if isinstance(store, RedisCacheStore):
            with discovery_fallback("redis cache stats"):
                # Lazily connect: _redis is None until the first cache op, so a fresh
                # zero-traffic instance would otherwise mislabel a live store as "noop".
                await store._connect()
                assert store._redis is not None
                total_keys = await store._redis.dbsize()
                # Embedded fakeredis (REQ-829) has no INFO command — report the keys it
                # can and label it "memory" so the UI shows it as an enabled store, not "noop".
                if store._redis.embedded:
                    return CacheStatsType(
                        total_keys=total_keys, hit_count=0, miss_count=0, store_type="memory"
                    )
                # Default INFO covers the memory, clients, and stats sections in one round-trip.
                redis_info = await store._redis.info()
                return CacheStatsType(
                    total_keys=total_keys,
                    hit_count=redis_info.get("keyspace_hits", 0),
                    miss_count=redis_info.get("keyspace_misses", 0),
                    store_type="redis",
                    used_memory_bytes=redis_info.get("used_memory"),
                    # Redis reports maxmemory=0 when unbounded; surface that as "no cap" (None).
                    max_memory_bytes=redis_info.get("maxmemory") or None,
                    evicted_keys=redis_info.get("evicted_keys"),
                    skipped_writes=await room.skipped(store._redis),
                    expired_keys=redis_info.get("expired_keys"),
                    connected_clients=redis_info.get("connected_clients"),
                    ops_per_sec=redis_info.get("instantaneous_ops_per_sec"),
                )
        return CacheStatsType(total_keys=0, hit_count=0, miss_count=0, store_type="noop")

    @strawberry.field
    async def cache_table_stats(self, info: StrawberryInfo) -> list[CacheTableStatType]:
        """Per-table cached-entry counts (empty when no cache store is configured)."""
        require_capability(info, "observability")
        from provisa.api.app import state

        from provisa.cache.tenancy import cache_place

        # REQ-595: the acting org's entries in the acting environment, no other org's.
        counts = await state.response_cache_store.table_entry_counts(cache_place(state))
        scope = catalog_scope(info)  # REQ-2152 (Q3): only the tables the caller reads
        return [
            CacheTableStatType(table_id=tid, cached_entries=n)
            for tid, n in counts.items()
            if scope.lists_table(tid)
        ]

    @strawberry.field
    async def region_choices(self) -> RegionChoicesType:  # REQ-1921
        """The org's regions and the connected one, for the admin's region fields."""
        from provisa.api.admin.region_defaults import connected_region
        from provisa.api.app import state
        from provisa.core.repositories.region import list_regions

        connected = connected_region()
        if connected is None:
            return RegionChoicesType(regions=[], connected=None)
        assert state.model_db is not None  # the org's model is open while it is served
        async with state.model_db.acquire() as conn:
            regions = [r.id for r in await list_regions(conn)]
        return RegionChoicesType(regions=regions, connected=connected)

    @strawberry.field
    async def cluster_nodes(self, info: StrawberryInfo) -> list[ClusterNodeType]:  # REQ-1916
        """The nodes now in the cluster, each with its mode and — when the platform declares
        regions — its region: whether any node does coordinator work, and where."""
        require_capability(info, "observability")
        from provisa.api.app import state
        from provisa.core.platform_state import nodes

        assert state.platform_state_db is not None  # brought up with the control planes at boot
        return [
            ClusterNodeType(
                node_id=n["node_id"],
                host=n["host"],
                pid=n["pid"],
                mode=n["mode"],
                region=n.get("region"),
                started_at=n["started_at"].isoformat(),
                last_seen=n["last_seen"].isoformat(),
            )
            for n in await nodes.live(state.platform_state_db)
        ]

    @strawberry.field
    async def hot_tables(self, info: StrawberryInfo) -> list[HotTableStatType]:
        """The tables Provisa keeps a copy of because of how they are used: hot (mirrored in
        Redis for JOIN inlining) and replicated because they are busy (REQ-826: past their Hot
        threshold, served from a replica — or read live while that replica is built).

        Both answer the same admin question, so they are one list with a kind on each row rather
        than two surfaces (REQ-241 keeps a table in at most one of them).
        """
        require_capability(info, "observability")
        from provisa.api.app import state

        hot = getattr(state, "hot_manager", None)
        entries: list[tuple[dict, str]] = [
            (e, "hot" if e["loaded"] else "hot_candidate")
            for e in (hot.snapshot() if hot is not None else [])
        ]
        from provisa.federation.replica_hot import busy_replicas

        entries += [
            (e, "replica" if e["serving"] else "replica_building")
            for e in await busy_replicas(state)
        ]
        # REQ-1922: carry each row's home region from the stored table region. A hot-tier entry
        # carries its table_id; a busy-replica entry carries (source_id, schema, table) as
        # catalog/schema/table_name (replica_hot keys the "catalog" field with the source id).
        by_id, by_key = await _table_region_maps(state)

        def _region_of(e: dict) -> str | None:
            if "table_id" in e:
                return by_id.get(e["table_id"])
            return by_key.get((e["catalog"], e["schema"], e["table_name"]))

        reads = _names_read(state, catalog_scope(info))  # REQ-2152 (Q3)
        return [
            HotTableStatType(
                table_name=e["table_name"],
                catalog=e["catalog"],
                schema_name=e["schema"],
                row_count=e["row_count"],
                kind=kind,
                region=_region_of(e),
            )
            for e, kind in entries
            if reads(e["table_name"])
        ]

    @strawberry.field
    async def replica_builds(self, info: StrawberryInfo) -> ReplicaBuildsType:  # REQ-1915
        """Every replica of the acting org and environment with its build: state, how it
        copies, when it started, rows copied and the running rate, and its last error — and the
        last failure of the step that brings replicas in line with the model."""
        require_capability(info, "observability")
        from datetime import UTC, datetime

        from provisa.api.admin._replica_builds import build_view
        from provisa.api.app import state
        from provisa.core.request_context import current_org
        from provisa.federation import replica_converge, replica_state

        # The tenant plane is the acting org's, in the acting environment: no other's rows.
        tenant_db = state.tenant_db
        if tenant_db is None:
            raise RuntimeError("replica builds: the org's control plane is not open")
        async with tenant_db.acquire() as conn:
            records = await replica_state.read_all(conn)
        now = datetime.now(UTC)
        failure = replica_converge.last_error.get(current_org.get(None))
        # REQ-1922: stamp each replica with its table's stored home region (key is source/schema/table).
        _, by_key = await _table_region_maps(state)
        reads = _names_read(state, catalog_scope(info))
        return ReplicaBuildsType(
            builds=[
                ReplicaBuildType(
                    **{
                        **(view := build_view(record, now)),
                        "indexes": [ReplicaIndexType(**i) for i in view["indexes"]],
                    },
                    region=by_key.get((record.key[0], record.key[1], record.key[2])),
                )
                for record in records
                if reads(record.key[2])  # REQ-2152 (Q3): only the tables the caller reads
            ],
            convergence_error=failure["cause"] if failure else None,
            convergence_error_at=failure["at"].isoformat() if failure else None,
        )

    @strawberry.field
    def approval_hook(self, info: StrawberryInfo) -> ApprovalHookStatusType:  # REQ-204, REQ-247
        """Whether an approval hook is in force and whether it covers every table, for the forms
        that set a table's or a source's flag: told to who may edit either."""
        if not has_capability(info, "source_registration"):
            require_capability(info, "table_registration")
        from provisa.api.app import state

        config = state.approval_hook_config
        return ApprovalHookStatusType(
            configured=config is not None,
            covers_all=config is not None and config.scope == "all",
        )

    @strawberry.field
    async def jdbc_source_setup(self, info: StrawberryInfo) -> JdbcSourceSetupType:  # REQ-2191
        """What a JDBC source's form offers: the engine its capabilities are set for, the
        standard drivers (with whether that engine attaches each), the SQL dialects it may be
        written in, and the capabilities."""
        require_capability(info, "source_registration")
        from provisa.api.admin.jdbc_source_admin import setup
        from provisa.api.app import state

        return setup(state.federation_engine)

    @strawberry.field
    async def materialize_store_info(self, info: StrawberryInfo) -> MaterializeStoreInfoType:
        """Identity of the durable materialization store (landed sources + MV cache)."""
        _require_materialized_read(info)
        from provisa.api.app import state

        engine = state.federation_engine
        store_ref = _safe_store_ref(engine)
        return MaterializeStoreInfoType(
            engine_name=engine.name,
            store_ref=store_ref,
            mv_count=len(_mvs_read(state, catalog_scope(info))),
            instance_local_store=_is_instance_local_store(store_ref),
        )

    # ── Admin: System Health ──

    @strawberry.field
    async def system_health(self, info: StrawberryInfo) -> SystemHealthType:
        """Return system component health status."""
        require_capability(info, "observability")
        from provisa.api.admin.system_health import collect_system_health

        return await collect_system_health(info.context["request"].app)

    # ── Admin: Scheduled Tasks ──

    @strawberry.field
    async def scheduled_tasks(self, info: StrawberryInfo) -> list[ScheduledTaskType]:
        """List the caller's org's triggers, from its model -- on a schedule or on a table's
        change or event (REQ-2054) -- with their last run and a schedule's next."""
        require_capability(info, "query_development")  # REQ-1327: a trigger runs a statement
        from provisa.api.app import state
        from provisa.core.request_context import require_current_org
        from provisa.scheduler.jobs import trigger_job_id

        from provisa.scheduler.trigger_runs import last_runs

        rows = await _visible_triggers(info)
        runs = await last_runs(state)
        org_id = require_current_org()
        scheduler = state._scheduler
        result = []
        for row in rows:
            job = (
                scheduler.get_job(trigger_job_id(row["id"], org_id))
                if scheduler is not None
                else None
            )
            next_run = (
                job.next_run_time.isoformat()
                if job is not None and job.next_run_time is not None
                else None
            )
            run = runs.get(row["id"])
            result.append(
                ScheduledTaskType(
                    id=row["id"],
                    name=row["name"],
                    fires_on=(
                        "schedule"
                        if row["cron"] is not None
                        else "change"
                        if row["on_event"] == "change"
                        else "event"
                    ),
                    cron_expression=row["cron"],
                    every_minutes=None,
                    on_table=row["on_table"],
                    on_event=row["on_event"],
                    webhook_url=row["url"],
                    kind=row["kind"],  # REQ-1003
                    sql=row["sql"],
                    command=row["command"],
                    agent=row["agent"],
                    person=row["person"],
                    role=row["role"],
                    enabled=row["enabled"],
                    last_run_at=run["ran_at"].isoformat() if run is not None else None,
                    last_outcome=run["outcome"] if run is not None else None,
                    last_error=run["error"] if run is not None else None,
                    last_fired_by=run["fired_by"] if run is not None else None,
                    next_run_at=next_run,
                )
            )
        scan = await _text_scan_task(runs.get(SCAN_TRIGGER_ID))
        return result if scan is None else [*result, scan]

    @strawberry.field
    async def trigger_load(
        self, info: StrawberryInfo, window_hours: int, rank_by: str
    ) -> TriggerLoadType:
        """REQ-2054 (TRIGGER LOAD): the load of the caller's org's triggers over the last
        ``window_hours`` (1, 24, 168 or 720): top triggers and top owners by total time or CPU
        (``rank_by``: time | cpu), and the runs that overlapped, were skipped or waited. Only the
        triggers the caller is shown in ``scheduledTasks`` are counted."""
        require_capability(info, "query_development")  # REQ-1327: as the triggers themselves
        from datetime import UTC, datetime

        from provisa.api.app import state
        from provisa.scheduler.trigger_load import load_view

        shown = {row["id"] for row in await _visible_triggers(info)}
        view = await load_view(state, datetime.now(UTC), window_hours, rank_by, shown=shown)

        def total(t: dict, by_trigger: bool) -> TriggerLoadTotalType:
            trigger_id, (owner_kind, owner_id) = (
                (t["key"], t["owner"]) if by_trigger else (None, t["key"])
            )
            return TriggerLoadTotalType(
                trigger_id=trigger_id,
                owner_kind=owner_kind,
                owner_id=owner_id,
                runs=t["runs"],
                skipped=t["skipped"],
                failed=t["failed"],
                total_ms=t["total_ms"],
                cpu_ms=t["cpu_ms"],
                engine_ms=t["engine_ms"],
                rows=t["rows"],
                max_wait_ms=t["max_wait_ms"],
            )

        def run(r: dict) -> TriggerLoadRunType:
            return TriggerLoadRunType(
                trigger_id=r["trigger_id"],
                owner_kind=r["owner_kind"],
                owner_id=r["owner_id"],
                fired_by=r["fired_by"],
                due_at=r["due_at"].isoformat(),
                started_at=r["started_at"].isoformat(),
                wait_ms=r["wait_ms"],
                duration_ms=r["duration_ms"],
                cpu_ms=r["cpu_ms"],
                rows=r["rows"],
                engine_ms=r["engine_ms"],
                outcome=r["outcome"],
                error=r["error"],
            )

        return TriggerLoadType(
            since=view["since"].isoformat(),
            window_hours=window_hours,
            rank_by=rank_by,
            top_triggers=[total(t, True) for t in view["top_triggers"]],
            top_owners=[total(t, False) for t in view["top_owners"]],
            overlapped=[run(r) for r in view["overlapped"]],
            skipped=[run(r) for r in view["skipped"]],
            waited=[run(r) for r in view["waited"]],
        )

    @strawberry.field
    async def text_embeddings(  # REQ-2282
        self, info: StrawberryInfo, table_id: Optional[int] = None
    ) -> list[TextEmbeddingType]:
        """Each ``natural_language`` column the caller is served (of table ``table_id``, when
        given) and where its embedding stands."""
        return await _listed_embeddings(info, table_id)

    # ── AI: Generate table description ──

    @strawberry.field
    async def generate_table_description(
        self,
        info: StrawberryInfo,
        table_id: Optional[str] = None,
        source_id: Optional[str] = None,
        schema_name: Optional[str] = None,
        table_name: Optional[str] = None,
        columns: Optional[list[str]] = None,
        domain_id: Optional[str] = None,
        domains: Optional[list[str]] = None,
    ) -> str:
        """Use LLM to generate a description for a table: a registered one by ``table_id``, or one
        the Register table form is about to register by its source, schema, name and columns.
        ``domains`` is the domain filter's selection (REQ-2357): a table outside it is refused;
        ``domain_id`` is the domain a table not yet registered is being registered in."""
        require_capability(info, "table_registration")
        subject = await _describe_subject(
            info, table_id, source_id, schema_name, table_name, columns, domain_id, domains
        )
        if isinstance(subject, str):
            return subject
        prompt = (
            f"You are a data catalog assistant. Write a concise one-to-two sentence description "
            f"for a database table named '{subject.table_name}' in schema '{subject.schema_name}' "
            f"from source '{subject.source_id}'. "
            f"Columns: {', '.join(subject.columns)}. "
            f"Respond with only the description text, no preamble."
        )
        try:
            result = await _call_llm(prompt, "table_description", max_tokens=256)
        except Exception as e:
            logging.getLogger(__name__).exception("generateTableDescription failed: %s", e)
            return ""
        logging.getLogger(__name__).info(
            "generateTableDescription result: %s", result[:100] if result else "(empty)"
        )
        return result

    @strawberry.field
    async def column_dependents(  # REQ-1484
        self,
        info: StrawberryInfo,
        table_id: str,
        renamed: Optional[list[str]] = None,
        removed: Optional[list[str]] = None,
    ) -> list[ColumnDependentsType]:
        """Artifacts that a pending alias rename or column drop would break.

        Advisory — the caller shows this before saving and the administrator decides. ``renamed`` and
        ``removed`` are PHYSICAL column names; a renamed column is matched by the exposed name it
        still carries in the registry, which is the name its dependents were authored against, so
        this must be asked BEFORE the save."""
        require_capability(info, "table_registration")
        from provisa.api.admin.column_dependents import dependents_for
        from provisa.api.admin.read_rights import reader_for

        pool = await _get_pool()
        async with pool.acquire() as conn:
            found = await dependents_for(
                conn,
                int(table_id),
                renamed=list(renamed or []),
                removed=list(removed or []),
                reader=reader_for(info),
            )
        return [
            ColumnDependentsType(
                column_name=name,
                dependents=[
                    ColumnDependentType(
                        kind=d.kind, name=d.name, detail=d.detail, breaks_on=d.breaks_on
                    )
                    for d in deps
                ],
            )
            for name, deps in found.items()
        ]

    @strawberry.field
    async def generate_column_description(
        self,
        info: StrawberryInfo,
        column_name: str,
        table_id: Optional[str] = None,
        source_id: Optional[str] = None,
        schema_name: Optional[str] = None,
        table_name: Optional[str] = None,
        columns: Optional[list[str]] = None,
        domain_id: Optional[str] = None,
        domains: Optional[list[str]] = None,
    ) -> str:
        """Use LLM to generate a description for a single column of a registered table
        (``table_id``) or of one the Register table form is about to register. ``domains`` and
        ``domain_id`` are as for ``generate_table_description`` (REQ-2357)."""
        require_capability(info, "table_registration")
        subject = await _describe_subject(
            info, table_id, source_id, schema_name, table_name, columns, domain_id, domains
        )
        if isinstance(subject, str):
            return subject
        others = ", ".join(c for c in subject.columns if c != column_name)
        prompt = (
            f"You are a data catalog assistant. Write a concise one-sentence description "
            f"for the column '{column_name}' in table '{subject.table_name}' "
            f"(schema '{subject.schema_name}', source '{subject.source_id}'). "
            f"Other columns in this table: {others}. "
            f"Respond with only the description text, no preamble."
        )
        try:
            return await _call_llm(prompt, "column_description", max_tokens=128)
        except Exception as e:
            logging.getLogger(__name__).exception("generateColumnDescription failed: %s", e)
            return ""


async def _describe_subject(
    info: StrawberryInfo,
    table_id: Optional[str],
    source_id: Optional[str],
    schema_name: Optional[str],
    table_name: Optional[str],
    columns: Optional[list[str]],
    domain_id: Optional[str],
    domains: Optional[list[str]],
):
    """The table a description is written for, after the caller is checked to read its source and
    its domain to be within the domain filter's selection ``domains`` (REQ-2357);
    a string is the answer to give in its place (the registered form's id is not a table)."""
    from provisa.api.admin.describe_subject import (
        DescribeSubject,
        require_describable,
        unregistered_subject,
    )

    subject = unregistered_subject(table_id, source_id, schema_name, table_name, columns, domain_id)
    if isinstance(subject, str):
        try:
            tid = int(subject)
        except ValueError:
            return ""
        pool = await _get_pool()
        async with pool.acquire() as conn:
            row = (
                await conn.execute_core(
                    select(registered_tables).where(registered_tables.c.id == tid)
                )
            ).fetchone()
            if row is None:
                return "Save the view first before generating descriptions"
            # Before its columns are read (REQ-2357).
            require_describable(info, row.source_id, row.table_name, row.domain_id, domains)
            col_rows = (
                await conn.execute_core(
                    select(table_columns.c.column_name)
                    .where(table_columns.c.table_id == tid)
                    .order_by(table_columns.c.id)
                )
            ).fetchall()
        return DescribeSubject(
            row.source_id,
            row.schema_name,
            row.table_name,
            [r.column_name for r in col_rows],
            row.domain_id,
        )
    require_describable(info, subject.source_id, subject.table_name, subject.domain_id, domains)
    return subject


async def _require_live_attach(source_id: str, what: str) -> None:
    """``introspect.require_live_attach`` for the app's state: refuse an engine-catalog listing
    of a source the bound engine holds no live attach of (REQ-1912)."""
    from provisa.api.admin.introspect import require_live_attach
    from provisa.api.app import state

    await require_live_attach(state, source_id, what)


async def _unattached_source(source_id: str):
    """``introspect.unattached_source`` for the app's state."""
    from provisa.api.admin.introspect import unattached_source
    from provisa.api.app import state

    return await unattached_source(state, source_id)


async def _source_for_introspection(source_id: str):
    """REQ-1673: the Source a native engine attaches from. The live config Source when the id is
    there; otherwise the control-plane row, whose ``password_ref`` carries the source's credential
    reference since REQ-1695 -- so a source created through the Sources form authenticates exactly
    like a config-declared one."""
    from provisa.api.app import state
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories.source import source_from_row

    for s in getattr(getattr(state, "config", None), "sources", None) or []:
        if s.id == source_id:
            return s
    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await source_repo.get(cast("Connection", _conn), source_id)
    if row is None:
        return None
    return source_from_row(row)


async def _google_sheets_columns(source_id: str, table_name: str) -> list[AvailableColumnType]:
    """REQ-1998: a sheet's columns where the engine lands Google Sheets through the Sheets API (it
    has no gsheets extension, so no engine catalog lists the sheet): its header row, each column
    typed by its values, read through the API as the landing reads it."""
    import asyncio as _asyncio

    from provisa.events.sheets_reader import read_sheet_columns

    source = await _source_for_introspection(source_id)
    if source is None:
        raise LookupError(f"no source {source_id!r} to read the columns of")
    columns = await _asyncio.to_thread(read_sheet_columns, source, table_name)
    return [AvailableColumnType(name=name, data_type=ir, comment=None) for name, ir in columns]


async def _cassandra_columns(
    source_id: str, keyspace: str, table_name: str
) -> list[AvailableColumnType]:
    """REQ-1676: the table's columns from the cluster's schema metadata, typed in the IR vocabulary,
    partition-key columns marked primary — engine-independent."""
    import asyncio as _asyncio

    from provisa.api.admin.introspect import _cassandra_connection_for, _es_source_row
    from provisa.api.app import state
    from provisa.cassandra.fetch import table_columns

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await _es_source_row(source_id, cast("Connection", _conn))
    if row is None:
        return []
    cols = await _asyncio.to_thread(
        table_columns, _cassandra_connection_for(row, state), keyspace, table_name
    )
    return [
        AvailableColumnType(
            name=c["name"],
            data_type=str(c["type"]).lower(),
            comment=None,
            is_primary_key=bool(c.get("partitionKey")),
        )
        for c in cols
    ]


async def _prometheus_columns(source_id: str, table_name: str) -> list[AvailableColumnType]:
    """REQ-1689: a mapping-DSL table's declared shape (timestamp, value column, the labels kept),
    else timestamp, value and every label the metric's series carry — engine-independent."""
    import asyncio as _asyncio
    import json as _json

    from provisa.api.admin.introspect import _es_source_row, _prometheus_connection_for
    from provisa.api.app import state
    from provisa.prometheus.fetch import metric_columns, table_metric

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await _es_source_row(source_id, cast("Connection", _conn))
    if row is None:
        return []
    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = _json.loads(mapping)
    entry = next((t for t in mapping.get("tables", []) if t.get("name") == table_name), None)
    if entry:
        _metric, value_column, _range = table_metric(mapping, table_name)
        cols = [("timestamp", "timestamp"), (value_column, "double")] + [
            (label, "text") for label in entry.get("labels_as_columns", [])
        ]
        return [AvailableColumnType(name=n, data_type=t, comment=None) for n, t in cols]
    cols = await _asyncio.to_thread(
        metric_columns, _prometheus_connection_for(row, state), table_name
    )
    return [
        AvailableColumnType(name=c["name"], data_type=str(c["type"]).lower(), comment=None)
        for c in cols
    ]


async def _pinot_columns(source_id: str, table_name: str) -> list[AvailableColumnType]:
    """REQ-1730: a live query's own ``dataSchema`` — Pinot has no separate DESCRIBE call (see
    provisa.pinot.fetch's own module doc) — typed in the IR vocabulary, engine-independent."""
    import asyncio as _asyncio

    from provisa.api.admin.introspect import _es_source_row
    from provisa.pinot.fetch import PinotConnection, table_columns

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await _es_source_row(source_id, cast("Connection", _conn))
    if row is None:
        return []
    conn = PinotConnection.build(
        row.get("host"),
        row.get("port"),
        (row.get("federation_hints") or {}).get("pinot_broker_url"),
    )
    cols = await _asyncio.to_thread(table_columns, conn, table_name)
    return [
        AvailableColumnType(name=c["name"], data_type=str(c["type"]).lower(), comment=None)
        for c in cols
    ]


async def _druid_columns(source_id: str, table_name: str) -> list[AvailableColumnType]:
    """REQ-1730: Druid's own INFORMATION_SCHEMA.COLUMNS, typed in the IR vocabulary."""
    import asyncio as _asyncio

    from provisa.api.admin.introspect import _es_source_row
    from provisa.druid.fetch import DruidConnection, table_columns

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await _es_source_row(source_id, cast("Connection", _conn))
    if row is None:
        return []
    conn = DruidConnection.build(row.get("host"), row.get("port"))
    cols = await _asyncio.to_thread(table_columns, conn, table_name)
    return [
        AvailableColumnType(name=c["name"], data_type=str(c["type"]).lower(), comment=None)
        for c in cols
    ]


async def _hive_s3_columns(
    source_id: str, schema_name: str, table_name: str
) -> list[AvailableColumnType]:
    """REQ-1730: a live DESCRIBE over a direct S3 Parquet read, typed in the IR vocabulary — see
    provisa.hive.fetch's own module doc."""
    import asyncio as _asyncio

    from provisa.api.admin.introspect import _es_source_row
    from provisa.hive.fetch import HiveS3Connection, table_columns

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await _es_source_row(source_id, cast("Connection", _conn))
    if row is None:
        return []
    conn = HiveS3Connection.build(row.get("database"), row.get("mapping") or {})
    cols = await _asyncio.to_thread(table_columns, conn, schema_name, table_name)
    return [
        AvailableColumnType(name=c["name"], data_type=str(c["type"]).lower(), comment=None)
        for c in cols
    ]


async def _redis_columns(source_id: str, table_name: str) -> list[AvailableColumnType]:
    """REQ-1675: a mapping-DSL table's declared columns, else the key column plus the fields of the
    prefix's hashes — engine-independent."""
    import asyncio as _asyncio
    import json as _json

    from provisa.api.admin.introspect import _es_source_row, _redis_connection_for
    from provisa.api.app import state
    from provisa.redis.fetch import prefix_columns

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await _es_source_row(source_id, cast("Connection", _conn))
    if row is None:
        return []
    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = _json.loads(mapping)
    cols = await _asyncio.to_thread(
        prefix_columns, _redis_connection_for(row, state), mapping, table_name
    )
    return [AvailableColumnType(name=n, data_type=t, comment=None) for n, t in cols]


async def _qdrant_columns(source_id: str, collection: str) -> list[AvailableColumnType]:
    """REQ-1983: a collection's columns -- its point id (the key), its payload's fields, its
    vectors."""
    from provisa.api.app import state
    from provisa.qdrant import introspect as _qdrant

    suggested = await _qdrant.columns(state, source_id, collection)
    return [
        AvailableColumnType(
            name=c["name"],
            data_type=c["data_type"],
            comment=None,
            path=c["path"],
            is_primary_key=c["is_primary_key"],
        )
        for c in suggested or []
    ]


async def _logs_columns(source_id: str, held_table: str | None = None) -> list[AvailableColumnType]:
    """REQ-1996: the columns of a Logs source's table: the row's own (its file, offset, raw text and
    parse error), its format's -- from the files' first lines for a format whose records name
    their own fields -- and its landing stamp. The file and offset are its key. ``held_table``: the
    table of the log a registered source holds (REQ-2451), whose columns are its log's too, and
    the ones it was registered with while the log is switched off."""
    import asyncio as _asyncio

    from provisa.api.app import state
    from provisa.federation.registry_view import registered_sources, registered_tables
    from provisa.logs.held import reading
    from provisa.logs.loader import key_columns, source_settings
    from provisa.logs.preview import columns

    source = next((s for s in await registered_sources(state) if s.id == source_id), None)
    if source is None:
        raise LookupError(f"no source {source_id!r} is registered")
    table = None
    if held_table is not None:
        table = next(
            (
                t
                for t in await registered_tables(state)
                if (t.source_id, t.schema_name, t.table_name)
                == (source_id, HELD_SCHEMA, held_table)
            ),
            None,
        )
        if table is None:
            raise LookupError(f"source {source_id!r} holds no log {held_table!r}")
        source = reading(source, table)
    settings = source_settings(source)
    if table is not None and not settings.on:
        return [
            AvailableColumnType(
                name=c.name, data_type=c.data_type, comment=None, is_primary_key=c.is_primary_key
            )
            for c in table.columns
        ]
    found = await _asyncio.to_thread(columns, settings)
    key = key_columns(settings)
    return [
        AvailableColumnType(name=name, data_type=ir, comment=None, is_primary_key=name in key)
        for name, ir in found
    ]


async def _cosmosdb_columns(source_id: str, container: str) -> list[AvailableColumnType]:
    """REQ-1982: a container's columns as its documents suggest them, its partition key as an
    optional parameter."""
    from provisa.api.app import state
    from provisa.cosmosdb import introspect as _cosmos

    suggested = await _cosmos.columns(state, source_id, container)
    return [
        AvailableColumnType(
            name=c["name"],
            data_type=c["data_type"],
            comment=None,
            path=c["path"],
            native_filter_type=c["native_filter_type"],
            native_filter_required=c["native_filter_required"],
        )
        for c in suggested or []
    ]


async def _mongodb_columns(
    source_id: str, database: str, collection: str
) -> list[AvailableColumnType]:
    """REQ-1730: a collection's columns as its documents suggest them."""
    from provisa.api.app import state
    from provisa.mongodb import introspect as _mongo

    suggested = await _mongo.columns(state, source_id, database, collection)
    return [
        AvailableColumnType(name=c.name, data_type=c.data_type, comment=None, path=c.path)
        for c in suggested or []
    ]


async def _code_columns(source_id: str, function: str) -> list[AvailableColumnType]:
    """REQ-1984, REQ-1993: a code table's columns as its function declares them (or, for a loosely
    typed row, as a preview suggests them), its parameters as query_arg parameters."""
    from provisa.api.app import state
    from provisa.codesource import discovery as _code

    suggested = await _code.columns(state, source_id, function)
    return [
        AvailableColumnType(
            name=c["name"],
            data_type=c["data_type"],
            comment=c["comment"],
            path=c["path"],
            native_filter_type=c["native_filter_type"],
            native_filter_required=c["native_filter_required"],
            # REQ-2192: the code's declared key (``@key``) marks its columns.
            is_primary_key=c["is_primary_key"],
        )
        for c in suggested or []
    ]


async def _elasticsearch_columns(source_id: str, table_name: str) -> list[AvailableColumnType]:
    """REQ-1672: a mapping-DSL table's declared columns, else the live index mapping flattened
    (``discover_schema``), typed in the IR vocabulary — engine-independent."""
    import asyncio as _asyncio
    import json as _json

    from provisa.api.admin.introspect import _es_connection_for, _es_source_row
    from provisa.api.app import state
    from provisa.elasticsearch.fetch import index_columns

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        row = await _es_source_row(source_id, cast("Connection", _conn))
    if row is None:
        return []
    mapping = row.get("mapping") or {}
    if isinstance(mapping, str):
        mapping = _json.loads(mapping)
    entry = next((t for t in mapping.get("tables", []) if t.get("name") == table_name), None)
    if entry and entry.get("columns"):
        return [
            AvailableColumnType(
                name=c["name"], data_type=str(c.get("data_type", "VARCHAR")).lower(), comment=None
            )
            for c in entry["columns"]
        ]
    index = entry["index"] if entry else table_name
    cols = await _asyncio.to_thread(index_columns, _es_connection_for(row, state), index)
    return [
        AvailableColumnType(name=c["name"], data_type=str(c["type"]).lower(), comment=None)
        for c in cols
    ]


async def _remote_source_columns(
    source_id: str, schema_name: str, table_name: str
) -> list[AvailableColumnType]:
    """A remote GraphQL / gRPC source table's columns: as registered, or -- for a table of a
    branded source that is not registered yet -- as the brand's schema offers them."""
    # REQ-1742: grpc_remote has the exact same gap graphql_remote already has this branch
    # for — no physical SQL catalog in the engine, column types live only in table_columns
    # (written at registration time by _register_schema/register_table, grpc_remote_router.py)
    # — so an updateTable grant call (columns supplied without data_type, as the UI's own
    # grant flow does) must read them back from there instead of falling through to engine
    # introspection and finding nothing ("no data type could be resolved from the source").
    # REQ-308/REQ-602: graphql_remote has no physical SQL catalog in the engine — its
    # column types live exclusively in table_columns, written at registration time by
    # _upsert_tables_to_semantic_layer. Read them back directly so that an updateTable
    # grant call (columns supplied without data_type) can resolve types from the already-
    # stored metadata rather than falling through to engine introspection and finding nothing.
    from sqlalchemy import select as _select

    from provisa.core.schema_org import registered_tables as _rt, table_columns as _tc

    pool = await _get_pool()
    async with pool.acquire() as _conn:
        _res = await _conn.execute_core(
            _select(_tc.c.column_name, _tc.c.data_type)
            .select_from(_tc.join(_rt, _rt.c.id == _tc.c.table_id))
            .where(
                _rt.c.source_id == source_id,
                _rt.c.schema_name == schema_name,
                _rt.c.table_name == table_name,
                _tc.c.data_type.is_not(None),
            )
        )
        _stored = [
            AvailableColumnType(name=r.column_name, data_type=r.data_type, comment=None)
            for r in _res.fetchall()
        ]
    if _stored:
        return _stored
    # REQ-322: a gRPC source's table is not registered until the steward registers it, so before
    # that its columns come from the source's proto.
    from provisa.api.app import state as _state

    _grpc = getattr(_state, "grpc_remote_sources", {}).get(source_id)
    if _grpc is not None:
        from provisa.grpc_remote.mapper import query_table_name

        for _q in _grpc.get("queries") or []:
            if query_table_name(_grpc.get("namespace", ""), _q) == table_name:
                return [
                    AvailableColumnType(name=c.name, data_type=c.type, comment=None)
                    for c in _q.columns
                ] + [
                    AvailableColumnType(name=f"_nf_{c.name}", data_type=c.type, comment=None)
                    for c in _q.input_fields
                ]
        return []
    # REQ-308/REQ-1923: a remote GraphQL source's table is not registered until the steward
    # registers it, so before that its columns come from the source's schema.
    from provisa.api.admin._graphql_table_registration import offered_columns, source_offer
    from provisa.api.app import state

    _offered = await source_offer(state, source_id)
    if _offered is None:
        return []
    return [
        AvailableColumnType(name=name, data_type=data_type, comment=comment)
        for name, data_type, comment in offered_columns(*_offered, table_name)
    ]


async def _remember_selected_columns(
    source_id: str, schema_name: str, table_name: str, columns: list[AvailableColumnType]
) -> None:
    """REQ-464: a table selected in the Register Table form has its columns fetched live, at
    once, from its source (``resolve_available_columns_metadata`` — never the search cache,
    which may not hold them yet). What was fetched is kept for searching."""
    if not columns:
        return
    from provisa.api.app import state
    from provisa.discovery.catalog_cache import record_table_columns

    await record_table_columns(
        state.tenant_db, source_id, schema_name, table_name, [c.name for c in columns]
    )


async def resolve_available_columns_metadata(
    source_id: str, schema_name: str, table_name: str
) -> list[AvailableColumnType]:
    """A source table's columns with the type registration suggests for each (REQ-1965). A column
    that is natively an array, a struct or a map is suggested as ``json`` and carries its hidden
    attributes, whichever reader listed it and however that reader spells the type: the decision
    is ``column_typing``'s alone."""
    from provisa.api.app import state
    from provisa.core.ir_types import column_typing

    # A column the source's own driver listed arrives typed, in the source's spelling. What is
    # left was listed by the bound engine, in the engine's spelling: recorded as the engine's,
    # since a cast into ``array(varchar)`` means nothing to the PostgreSQL source behind it.
    listed_by = state.federation_engine.engine.dialect
    columns = await _introspect_available_columns(source_id, schema_name, table_name)
    for column in columns:
        if column.native_type or not column.data_type:
            continue  # typed by its own reader (the source's driver), or not typed at all
        typing = column_typing(column.data_type, listed_by)
        if typing.native_type:
            column.data_type = typing.data_type
            column.array_depth = typing.array_depth
            column.element_type = typing.element_type
            column.native_type = typing.native_type
            column.native_platform = typing.native_platform
    # REQ-1923 (amended 2026-12-12): what registering the table would tag, shown before it is.
    source_type = state.source_types.get(source_id)
    if source_type is not None:
        from types import SimpleNamespace

        from provisa.core.registration_tags import offered, offered_by
        from provisa.core.source_type_descriptor import descriptor

        table = SimpleNamespace(
            source_id=source_id, schema_name=schema_name, table_name=table_name, columns=columns
        )
        if source_id == DERIVED_SOURCE_ID:
            # REQ-2281: what the derived source supplies goes by the view's domain and alias, which
            # its registration states. A view not registered lists no column, so none is tagged.
            from provisa.core.repositories.table import get_by_name

            pool = await _get_pool()
            async with pool.acquire() as conn:
                registered = await get_by_name(conn, source_id, schema_name, table_name)
            if registered is None:
                return columns
            table.domain_id = registered["domain_id"]
            table.alias = registered["alias"]
        if descriptor(source_type).brand_tags is None:
            supplied = offered(source_type, table).columns
        else:  # the source's row says its brand
            pool = await _get_pool()
            async with pool.acquire() as conn:
                supplied = (await offered_by(conn, source_type, table)).columns
        for column in columns:
            column.supplied_tags = list(supplied.get(column.name, ()))
    return columns


async def _derived_view_columns(schema_name: str, table_name: str) -> list[AvailableColumnType]:
    """A derived view's columns: those it is registered with. A derived view is no object in any
    engine's catalog -- it is expanded into the statement that reads it -- and every column of
    one is typed when it is registered (REQ-1426), so that record is its schema."""
    from provisa.core.repositories.table import registered_columns

    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await registered_columns(conn, DERIVED_SOURCE_ID, schema_name, table_name)
    return [
        AvailableColumnType(
            name=row["column_name"],
            data_type=row["data_type"],
            comment=row["description"],
            is_primary_key=bool(row["is_primary_key"]),
        )
        for row in rows
    ]


#: REQ-2320: set while the column check lists the registered tables. It compares the types a source
#: states, so an operation answering a map, whose columns the spec types only as its values, is not
#: called: its registered columns are listed with the spec's type of a value.
listing_without_calls: ContextVar[bool] = ContextVar("listing_without_calls", default=False)


async def _registered_map_columns(
    source_id: str, schema_name: str, table_name: str, query: Any
) -> list[dict]:
    """The registered columns of an operation answering a map, but its parameters, each typed as
    its spec types the map's values (:data:`listing_without_calls`)."""
    from provisa.api.admin.introspect import openapi_parameter_columns
    from provisa.api.admin.schema_helpers import map_value_type
    from provisa.core.repositories.table import registered_columns

    parameters = {c["name"] for c in openapi_parameter_columns(query)}
    value_type = map_value_type(query)
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await registered_columns(conn, source_id, schema_name, table_name)
    return [
        {"name": r["column_name"], "type": value_type}
        for r in rows
        if r["column_name"] not in parameters
    ]


# REQ-2234: Register Table reads the columns of every table it lists, one after another, and an
# OpenAPI table's columns come from its source's parsed spec. Parsing Stripe's spec (273 read
# operations) took seconds, once per table read. A loaded spec is parsed once; a spec loaded again
# (a new dict in state.openapi_specs) is parsed again. The held spec keeps its identity unique.
_parsed_specs: dict[str, tuple[dict, list]] = {}


def _spec_queries(source_id: str, spec: dict) -> list:
    """The read operations of `source_id`'s loaded `spec`, parsed once per loaded spec."""
    from provisa.openapi.mapper import parse_spec

    held = _parsed_specs.get(source_id)
    if held is None or held[0] is not spec:
        held = (spec, parse_spec(spec)[0])
        _parsed_specs[source_id] = held
    return held[1]


async def _jira_columns(
    source_id: str, schema_name: str, table_name: str
) -> list[AvailableColumnType]:
    """One Jira form's columns (REQ-2069), each with the field it reads as its path: what the
    column is tagged with at registration goes by its field, not by its name."""
    from provisa.api.admin.introspect import jira_form_columns
    from provisa.core.ir_types import column_typing
    from provisa.federation.jira import PRIMARY_KEY

    columns: list[AvailableColumnType] = []
    for name, data_type, field_id, _read_only in await jira_form_columns(
        source_id, schema_name, table_name
    ):
        typing = column_typing(data_type, "jira")
        columns.append(
            AvailableColumnType(
                name=name,
                data_type=typing.data_type,
                comment=None,
                is_primary_key=name in PRIMARY_KEY,
                path=field_id,
                array_depth=typing.array_depth,
                element_type=typing.element_type,
                native_type=typing.native_type,
                native_platform=typing.native_platform,
            )
        )
    return columns


async def _introspect_available_columns(
    source_id: str, schema_name: str, table_name: str
) -> list[AvailableColumnType]:
    """Introspect a source table's columns with their data types and comments.

    Source-of-truth type resolution used both by the admin ``availableColumnsMetadata`` query and by
    registration (``_build_columns_for_input``) to guarantee every persisted column carries a
    non-null data_type. OpenAPI sources derive columns from the operation schema + params; relational
    sources read the engine information_schema.
    """
    from provisa.api.app import state

    if source_id == DERIVED_SOURCE_ID:
        return await _derived_view_columns(schema_name, table_name)
    source_type = state.source_types.get(source_id, "")
    if source_type == "dbt":  # REQ-2228: the warehouse's columns, with the manifest's descriptions
        from provisa.api.admin._dbt_table_registration import model_columns

        return await model_columns(source_id, schema_name, table_name)
    if source_type in ("graphql_remote", "grpc_remote"):
        return await _remote_source_columns(source_id, schema_name, table_name)
    # REQ-1672 (and the same engine-independent readers for the types below): the app's own native
    # reader types a table only when the bound engine has NO live connector for the type. An engine
    # that reaches the source live (Trino's elasticsearch/cassandra/... connectors) types it through
    # its own information_schema — the generic path below — exactly as it reads it. The native
    # reader dials ``sources.host``, which is the ENGINE-visible address (trino_system_catalogs.
    # engine_visible_address); under a live-connector engine the app is not the reader, so that
    # address need not resolve from the app at all.
    # REQ-1912: "reaches live" is judged for THIS source, not only its type: a source the operator
    # floors has no live attach on any engine, and is typed by the app's own reader like one the
    # engine only lands.
    if (
        not _engine_reaches_live(state, source_type)
        or await _unattached_source(source_id) is not None
    ):
        if source_type == "elasticsearch":
            return await _elasticsearch_columns(source_id, table_name)
        if source_type == "cosmosdb":
            return await _cosmosdb_columns(source_id, table_name)
        if source_type == "mongodb":
            return await _mongodb_columns(source_id, schema_name, table_name)
        if source_type == "qdrant":
            return await _qdrant_columns(source_id, table_name)
        if source_type in CODE_SOURCE_TYPES:
            return await _code_columns(source_id, table_name)
        if source_type == "redis":
            return await _redis_columns(source_id, table_name)
        if source_type == "cassandra":
            return await _cassandra_columns(source_id, schema_name, table_name)
        if source_type == "prometheus":
            return await _prometheus_columns(source_id, table_name)
        if source_type == "pinot":
            return await _pinot_columns(source_id, table_name)
        if source_type == "druid":
            return await _druid_columns(source_id, table_name)
        if source_type == "hive_s3":
            return await _hive_s3_columns(source_id, schema_name, table_name)
        if source_type == "google_sheets":
            return await _google_sheets_columns(source_id, table_name)
    if source_type == "google_workspace":
        # REQ-1923: a canonical mail table's columns are the canonical ones, by definition.
        from provisa.core.canonical_mail import identity_columns, landing_columns
        from provisa.google_workspace.loader import TABLES as _MAIL_TABLES, UnknownMailTable

        if table_name not in _MAIL_TABLES:
            raise UnknownMailTable(table_name)
        return [
            AvailableColumnType(
                name=name,
                data_type=ir_type,
                comment=None,
                is_primary_key=name in identity_columns(table_name),
            )
            for name, ir_type in landing_columns(table_name)
        ]
    if source_type == "microsoft_365":
        # REQ-1923: likewise the canonical columns, by definition.
        from provisa.core.canonical_mail import identity_columns, landing_columns
        from provisa.microsoft365.loader import TABLES as _M365_TABLES
        from provisa.microsoft365.loader import UnknownMailTable as _UnknownM365Table

        if table_name not in _M365_TABLES:
            raise _UnknownM365Table(table_name)
        return [
            AvailableColumnType(
                name=name,
                data_type=ir_type,
                comment=None,
                is_primary_key=name in identity_columns(table_name),
            )
            for name, ir_type in landing_columns(table_name)
        ]
    if source_type == "logs":
        return await _logs_columns(source_id)
    if schema_name == HELD_SCHEMA:
        return await _logs_columns(source_id, table_name)  # REQ-2451
    if source_type == "jira":
        return await _jira_columns(source_id, schema_name, table_name)
    if source_type == "quickbooks":
        # REQ-2197: an entity's columns are the catalog's, typed as QuickBooks' schema types them.
        from provisa.api_source.persist import data_type_for_api_column
        from provisa.quickbooks.entities import columns_of, entity

        return [
            AvailableColumnType(
                name=c.name,
                data_type=data_type_for_api_column(c.type),
                comment=None,
                is_primary_key=c.name == "id",
            )
            for c in columns_of(entity(table_name))
        ]
    if source_type == "rss":
        # REQ-1745: an rss/Atom feed has no catalog to introspect at all (native_schemas/
        # native_tables give it a synthetic single "default"/<source_id> pick so the picker isn't
        # permanently empty, but there is still no live relation to DESCRIBE). The columns are
        # exactly RSSNotificationProvider's own item shape (rss_provider.py's parse_feed/poll_once
        # build one dict per item with exactly these keys) — declaring anything else would silently
        # diverge from what the provider actually lands.
        return [
            AvailableColumnType(name="id", data_type="text", comment=None),
            AvailableColumnType(name="title", data_type="text", comment=None),
            AvailableColumnType(name="link", data_type="text", comment=None),
            AvailableColumnType(name="description", data_type="text", comment=None),
            AvailableColumnType(name="published", data_type="timestamp", comment=None),
        ]
    if source_type == "kafka" and schema_name == "default":
        # REQ-1766: same placeholder reasoning as websocket below — reached only for a kafka
        # source with no kafka_topics rows (native_schemas's data-driven "kafka" vs "default"
        # split, see that function). A source WITH pre-declared topics (schema_name="kafka",
        # REQ-147) is provisioned entirely at boot from static config and never reaches this
        # resolver through the dynamic Register Table UI flow, so that case is intentionally left
        # alone here — no regression, nothing to reconcile.
        return [
            AvailableColumnType(name="id", data_type="text", comment=None),
            AvailableColumnType(name="value", data_type="text", comment=None),
        ]
    if source_type == "websocket":
        # REQ-1745: a websocket event's shape is whatever the remote socket happens to send —
        # there is no catalog to introspect. Genuine placeholder (id/value), not introspection; a
        # proper "define your own columns" input (mirroring neo4j/sparql's custom-projection mode)
        # is the real fix and is left as a follow-up — this at least makes ONE table registrable
        # end to end instead of the column list being permanently empty and submit permanently
        # blocked on "at least one column must be selected". "id" is declared here (unlike
        # ingest below) so the steward has an eligible primary-key column to check — CDC landing
        # (push_wiring.py) hard-requires one.
        return [
            AvailableColumnType(name="id", data_type="text", comment=None),
            AvailableColumnType(name="value", data_type="text", comment=None),
        ]
    if source_type == "ingest":
        # REQ-1745: same placeholder reasoning as websocket above, but "id" is deliberately NOT
        # one of the offered names — provisa/ingest/ddl.py's generate_create_table ALWAYS injects
        # its own ``id SERIAL PRIMARY KEY`` for an ingest backing table, so a steward-declared "id"
        # column would collide with it (duplicate column) the moment CREATE TABLE ran.
        return [
            AvailableColumnType(name="ext_id", data_type="text", comment=None),
            AvailableColumnType(name="value", data_type="text", comment=None),
        ]
    # "files" had its own hand-rolled SimpleNamespace + introspect_columns call here, predating
    # REQ-1690's conversion of DuckDBFilesConnector to _DuckDBPgwireConnector (same live ATTACH
    # mechanism sharepoint/splunk already use). It built an incomplete synthetic Source (no
    # mapping/federation_hints), which _files_operand now needs — verified live: raised
    # AttributeError, silently caught, reported as "no data type could be resolved" for every
    # column. Removed rather than patched: "files" now falls through to the same generic
    # _source_for_introspection + introspect_columns path below that sharepoint/splunk already
    # use correctly, instead of maintaining a second, divergent construction of the same call.
    # An OpenAPI source's tables are its spec's operations under any schema name: a configuration
    # may name another than the "openapi" the picker offers, and spell the operation in snake case.
    if "openapi" in (source_type, schema_name) and await _ensure_openapi_spec(source_id):
        from provisa.api.admin.introspect import openapi_parameter_columns
        from provisa.api_source.openapi_endpoint import normalize_op_id
        from provisa.openapi.register import _schema_to_columns

        queries = _spec_queries(source_id, state.openapi_specs[source_id]["spec"])
        wanted = normalize_op_id(table_name)
        q = next((q for q in queries if normalize_op_id(q.operation_id) == wanted), None)
        if q is None:
            return []
        cols = _schema_to_columns(q.response_schema)
        if not cols and not q.path_params and (q.response_schema or {}).get("additionalProperties"):
            if listing_without_calls.get():
                cols = await _registered_map_columns(source_id, schema_name, table_name, q)
            else:
                spec = state.openapi_specs.now("the Sources page lists columns").get(source_id)
                cols = await _dynamic_openapi_columns(spec["base_url"], q)
        existing = {c["name"] for c in cols}
        cols += [c for c in openapi_parameter_columns(q) if c["name"] not in existing]
        return [
            AvailableColumnType(
                name=c["name"],
                data_type=c["type"],
                comment=c.get("description"),
                native_filter_type=c.get("native_filter_type"),
                native_filter_required=c.get("native_filter_required"),
            )
            for c in cols
        ]
    # REQ-1732: trino-as-a-SOURCE has a live SourcePool (a real DIRECT driver,
    # executor/drivers/registry.py's `_make_trino`) but no engine attaches it live except another
    # Trino — checked BEFORE the native-engine seam below, which only covers ATTACH-mechanism
    # sources and would otherwise fall through to the generic engine-catalog query against a
    # catalog that does not exist pre-registration (see native_schemas's trino branch).
    from provisa.api.admin.introspect import native_column_typings

    # databricks/bigquery need config_conn to look up the source's stored catalog/project
    # (see native_schemas's databricks/bigquery branches) — acquire one the same way the
    # "files" branch above does.
    pool = await _get_pool()
    async with pool.acquire() as _cc:
        native = await native_column_typings(
            source_id,
            source_type,
            schema_name,
            table_name,
            state.source_pools.now("the Sources page lists columns"),
            _cc,
        )
    if native:
        from provisa.api.admin.introspect import native_primary_keys

        # Primary keys are decoration on the result; column types are the contract (see below).
        native_pks: list[str] | None = None
        with discovery_fallback(f"primary keys for {source_id!r}.{schema_name}.{table_name}"):
            native_pks = await native_primary_keys(
                source_id,
                source_type,
                schema_name,
                table_name,
                state.source_pools.now("the Sources page lists columns"),
            )
        pk_names = set(native_pks or [])
        listed = [
            AvailableColumnType(
                name=name,
                data_type=typing.data_type,
                comment=None,
                is_primary_key=name in pk_names,
                array_depth=typing.array_depth,
                element_type=typing.element_type,
                native_type=typing.native_type,
                native_platform=typing.native_platform,
            )
            for name, typing in native
        ]
        if source_type == "jdbc":
            # REQ-2191: each column offered as an optional column_value parameter, the floor's
            # equality filter; a steward marks which are required.
            from provisa.jdbc_source.table import parameters_of

            listed += [
                AvailableColumnType(
                    name=p["name"],
                    data_type=p["data_type"],
                    comment=None,
                    path=p["path"],
                    native_filter_type=p["native_filter_type"],
                    native_filter_required=p["native_filter_required"],
                )
                for p in parameters_of([{"name": c.name, "data_type": c.data_type} for c in listed])
            ]
        return listed
    # REQ-1912: the engine lists only a source it holds a live attach of. With none, a table the
    # driver listed and found no columns for has none to report; a source the driver cannot list
    # at all is refused, naming it.
    if native is None:
        await _require_live_attach(source_id, "columns")
    elif await _unattached_source(source_id) is not None:
        return []
    # REQ-1673: on a native engine the source's catalog does not exist before a table is
    # registered; the introspection seam attaches the raw source and DESCRIBEs the table.
    if state.federation_engine.engine.native_store is not None:
        src = await _source_for_introspection(source_id)
        if src is not None:
            # REQ-1695: inside the org's vault — see available_schemas.
            async with _bound_to_request_org():
                described = await asyncio.to_thread(
                    state.federation_engine.introspect_columns, src, schema_name, table_name
                )
            if described:
                return [
                    AvailableColumnType(
                        name=name,
                        data_type=str(dtype).lower(),
                        comment=None,
                        listed_by=state.federation_engine.engine.dialect,
                    )
                    for name, dtype in described.items()
                ]
    catalog = state.catalog_for(source_id)
    cols_meta: list[AvailableColumnType] = []
    # Two INDEPENDENT introspection reads, each with its own boundary. Constraint metadata is
    # optional — many engine connectors (Cassandra, Elasticsearch, Kafka, Druid, …) implement
    # information_schema.columns but not table_constraints/key_column_usage, and asking for the
    # missing view raises TABLE_NOT_FOUND. Sharing one boundary made that raise abandon the column
    # read too, so every such source resolved ZERO column types and registration was refused with
    # "no data type could be resolved" (_ensure_source_column_types, _table_ops.py:214) — a source
    # Trino can read perfectly well. Primary keys are decoration on the result; column types are
    # the contract. They must not fail together.
    pk_cols: set[str] = set()
    with discovery_fallback(f"engine primary keys for {source_id!r}.{schema_name}.{table_name}"):
        pk_res = await run_admin_catalog_sql(
            state,
            state.federation_engine,
            f"SELECT kcu.column_name "
            f'FROM "{catalog}".information_schema.table_constraints tc '
            f'JOIN "{catalog}".information_schema.key_column_usage kcu '
            f"  ON tc.constraint_name = kcu.constraint_name "
            f"  AND tc.table_schema = kcu.table_schema "
            f"  AND tc.table_name = kcu.table_name "
            f"WHERE tc.table_schema = '{schema_name}' AND tc.table_name = '{table_name}' "
            f"  AND tc.constraint_type = 'PRIMARY KEY'",
            "source catalog",
        )
        pk_cols = {row[0] for row in pk_res.rows}
    with discovery_fallback(f"engine column metadata for {source_id!r}.{schema_name}.{table_name}"):
        col_res = await run_admin_catalog_sql(
            state,
            state.federation_engine,
            f"SELECT column_name, data_type, comment "
            f'FROM "{catalog}".information_schema.columns '
            f"WHERE table_schema = '{schema_name}' "
            f"AND table_name = '{table_name}' "
            f"ORDER BY ordinal_position",
            "source catalog",
        )
        cols_meta = [
            AvailableColumnType(
                name=row[0],
                data_type=row[1],
                comment=row[2],
                is_primary_key=row[0] in pk_cols,
                listed_by=state.federation_engine.engine.dialect,
            )
            for row in col_res.rows
        ]
    return cols_meta


async def offered_tables(source_id: str, schema_name: str) -> list[AvailableTableType]:
    """The tables a source offers under ``schema_name``. What the Register Table form offers, and
    what a files source's registration is checked against (REQ-788)."""
    from provisa.api.app import state

    listed = await _tables_as_listed(source_id, schema_name)
    if state.source_types.get(source_id) != "files":
        return listed
    from provisa.api.admin._file_glob import tables_inside

    pool = await _get_pool()
    async with pool.acquire() as config_conn, _bound_to_request_org():
        return await tables_inside(config_conn, source_id, listed)


async def _tables_as_listed(source_id: str, schema_name: str) -> list[AvailableTableType]:
    """The tables listed under ``schema_name``: native introspection first, else the bound
    engine's listing."""
    from provisa.api.app import state
    from provisa.api.admin.introspect import native_tables

    source_type = state.source_types.get(source_id, "")
    if source_type == "openapi":
        await _ensure_openapi_spec(source_id)
    pool = await _get_pool()
    result = None
    if not await _engine_lists(state, source_id, source_type):
        async with pool.acquire() as config_conn:
            with discovery_fallback(f"native tables for {source_id!r}"):
                result = await native_tables(
                    source_id,
                    source_type,
                    schema_name,
                    state.source_pools.now("the Sources page lists tables"),
                    config_conn,
                    state,
                )
    if result is not None:
        return result
    # the engine fallback
    from provisa.api.admin.introspect import PROVISA_INTERNAL_TABLES

    skip = PROVISA_INTERNAL_TABLES if schema_name.lower() == "public" else frozenset()
    # REQ-1912: the engine lists only a source it holds a live attach of.
    await _require_live_attach(source_id, "tables")
    # REQ-1673: see available_schemas — list through the attached raw source on a native engine.
    src = await _source_for_introspection(source_id)
    if src is not None:
        # REQ-1695: inside the org's vault — see available_schemas.
        async with _bound_to_request_org():
            seam = await asyncio.to_thread(
                state.federation_engine.introspect_tables, src, schema_name
            )
        if seam is not None:
            return [AvailableTableType(name=n, comment=None) for n in seam if n.lower() not in skip]
    catalog = state.catalog_for(source_id)
    tables: list[AvailableTableType] = []
    with discovery_fallback(f"engine tables for {source_id!r}"):
        res = await run_admin_catalog_sql(
            state,
            state.federation_engine,
            f'SELECT table_name FROM "{catalog}".information_schema.tables '
            f"WHERE lower(table_schema) = lower('{schema_name}') "
            f"AND table_type = 'BASE TABLE' "
            f"ORDER BY table_name",
            "source catalog",
        )
        tables = [
            AvailableTableType(name=row[0], comment=None)
            for row in res.rows
            if row[0].lower() not in skip
        ]
    return tables
