# Copyright (c) 2026 Kenneth Stott
# Canary: f60382a1-5df1-4ae3-aca5-e4e0d6139efc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Strawberry types mirroring Pydantic config models."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import enum

import strawberry

from provisa.api.admin._table_reads import TableReads

if TYPE_CHECKING:
    # ``strawberry.scalars.JSON`` is ``NewType("JSON", object)``, so no dict literal is assignable
    # to it and every ``params={...}`` / ``variables={...}`` site in the mutation resolvers reads as
    # a type error -- 115 of them, all of the same shape. The GraphQL schema is built from the
    # RUNTIME annotation (strawberry resolves it with ``get_type_hints`` against this module), so
    # naming the mapping here gives the checker the shape the code actually passes while strawberry
    # still receives its scalar and the published schema keeps saying ``JSON``.
    JsonScalar = dict[str, Any]
else:
    JsonScalar = strawberry.scalars.JSON

# Requirements: REQ-012, REQ-013, REQ-019, REQ-040, REQ-041, REQ-042, REQ-135, REQ-247, REQ-252, REQ-262, REQ-402


class ClientText:  # REQ-2087
    """A typed answer's ``message`` and ``error``, told as a client is told an error's text: the
    admin API answers them in a 200, past the error-response middleware."""

    def __post_init__(self) -> None:
        from provisa.api.engine_error_names import client_text

        for name in ("message", "error"):
            said = getattr(self, name, None)
            if isinstance(said, str):
                setattr(self, name, client_text(said))


@strawberry.type
class CalendarType:  # REQ-962: a named, versioned snapshot-boundary calendar
    name: str
    version: str
    base_system: str = "gregorian"  # gregorian | fiscal | retail_445
    tz: str = "UTC"
    fiscal_anchor_month: int = 1
    fiscal_anchor_day: int = 1
    retail_anchor: str | None = None  # ISO date; retail_445 reference year start
    week_start: int = 0  # 0 = Monday
    holidays: list[str] = strawberry.field(default_factory=list)  # ISO dates, immutable per version
    weekend: list[int] = strawberry.field(default_factory=lambda: [5, 6])  # weekday ints (Sat, Sun)
    day_close: str | None = None  # REQ-2111: local close of the day, "HH:MM"; None = midnight


@strawberry.input
class CalendarInput:  # REQ-962
    name: str
    version: str
    base_system: str = "gregorian"
    tz: str = "UTC"
    fiscal_anchor_month: int = 1
    fiscal_anchor_day: int = 1
    retail_anchor: str | None = None
    week_start: int = 0
    holidays: list[str] = strawberry.field(default_factory=list)
    weekend: list[int] = strawberry.field(default_factory=lambda: [5, 6])
    day_close: str | None = None  # REQ-2111


@strawberry.type
class SourceCdcConfigType:  # REQ-824
    bootstrap_servers: str
    topic_prefix: str
    schema_registry_url: str | None = None
    # REQ-1951: how the registry is reached. The password and the token are returned as the
    # vault references the row holds, never as credentials.
    schema_registry_auth: str = "none"
    schema_registry_username: str | None = None
    schema_registry_password: str | None = None
    schema_registry_token: str | None = None
    schema_registry_client_cert: str | None = None
    schema_registry_client_key: str | None = None
    schema_registry_ca: str | None = None
    consumer_group_id: str | None = (
        None  # REQ-931: None = inherit Provisa-level cdc_consumer_group_id
    )


# REQ-2262: what became of each step of a source's setup. Lowercase members: the GraphQL values
# are the outcomes as the store and a configuration write them.
@strawberry.enum
class SetupTablesOutcome(enum.Enum):  # REQ-2262
    registered = "registered"
    skipped = "skipped"


@strawberry.enum
class SetupRelationshipsOutcome(enum.Enum):  # REQ-2262
    found = "found"
    none_found = "none_found"
    skipped = "skipped"


@strawberry.enum
class SetupQueryOutcome(enum.Enum):  # REQ-2262
    opened = "opened"
    done = "done"
    skipped = "skipped"


@strawberry.type
class SourceSetupOutcomesType:  # REQ-2262
    """What became of each step of the source's setup, shared by every user and environment;
    null = not decided yet. ``decided_at`` (ISO 8601): when every step was last decided, null
    while any step is open."""

    tables: SetupTablesOutcome | None = None
    relationships: SetupRelationshipsOutcome | None = None
    query: SetupQueryOutcome | None = None
    decided_at: str | None = None


@strawberry.type
class SourceType:  # REQ-012
    id: str
    type: str

    @strawberry.field
    def row_fetch_by_keys(self) -> bool:  # REQ-1865
        """Whether this source's type fetches rows by primary key, so a table of it may be
        replicated row by row (core.source_registry). For a type whose fetch is each table's
        own (a remote GraphQL source), whether a table may have one: its save says."""
        from provisa.core.source_registry import supports_row_fetch_by_keys

        return supports_row_fetch_by_keys(self.type)

    # The fields that locate or authenticate to the source are null for a caller without
    # source_registration (see _row_mappers._source_from_row).
    host: str | None
    port: int | None
    database: str | None
    username: str | None
    dialect: str
    cache_enabled: bool
    cache_ttl: int | None
    replicate: int | None  # REQ-826: NULL = Default; -1 never, N hot, 0 always
    region: str | None  # REQ-1921: the region its new tables start in; null = none
    load_protected: bool = False  # REQ-1141: scheduled-refresh-only load protection
    off_peak_window: str | None = None  # REQ-1141: "HH:MM-HH:MM" maintenance window
    off_peak_tz: str = "UTC"  # REQ-1141: IANA zone for the window
    max_live_concurrency: int | None = None  # REQ-1909: None = no cap on concurrent live reads
    sentinel_path: str | None = None  # REQ-1148: freshness marker URL
    download_from: str | None = None  # REQ-2113: where its file is downloaded from
    freshness_gate: bool = False  # REQ-860: gate reads on the source's freshness decision
    approval_hook: bool = False  # REQ-204: the approval hook is asked for its every table
    gql_naming_convention: str | None = None
    path: str | None = None
    allowed_domains: list[str] = strawberry.field(default_factory=list)
    description: str = ""
    mapping_json: str | None = "{}"
    # REQ-1736: read-side counterpart of SourceInput.federation_hints_json — without this, a
    # source's warehouse extras (Snowflake warehouse/role, Databricks http_path, ...) round-trip
    # into the store on create but can never be read back into the edit form, so a save-then-edit
    # silently drops them from the form (though not from the store, since update_source only
    # overwrites federation_hints when the input actually carries a federation_hints_json). Also
    # the channel rss's feed_url and websocket's subscribe_payload round-trip through (REQ-1739).
    federation_hints_json: str | None = "{}"
    # What the source's password field holds, as its operator entered it: the value, or a
    # reference they typed. Exposed so the form shows the field's own text again, and so a caller
    # re-registering an already-validated source on a second engine (the cross-engine swap
    # replay) can carry the same field forward.
    password_ref: str | None = ""
    change_signal: str = "ttl"  # REQ-929: source default change signal (inherited by its tables)
    is_system: bool = False  # a source Provisa runs for itself: not offered by Register table
    # REQ-1921: out of production until put back (withdrawSource / putBackSource).
    withdrawn: bool = False
    cdc: SourceCdcConfigType | None = None  # REQ-824: source-level CDC transport
    # REQ-2404: why this PostgreSQL source's indexes could not be read; None where they were, and
    # for any other source.
    indexes_unread: str | None = None
    # REQ-1914: why the engine could not attach this source at its last save or change; None where
    # it did.
    engine_unattached: str | None = None
    # REQ-2262: the setup stepper's record (setSourceSetupOutcomes).
    setup_outcomes: SourceSetupOutcomesType = strawberry.field(
        default_factory=SourceSetupOutcomesType
    )


@strawberry.type
class GovDataSubjectType:  # REQ-540
    """A subject an AskAmerica source can be given, and the adapter schemas it brings."""

    value: str
    label: str
    schemas: list[str]


@strawberry.type
class GovDataSubjectsType:  # REQ-540, REQ-541
    """What the Sources form offers for an AskAmerica source: the subjects, and the linker
    schemas every such source serves whatever subjects it is given."""

    subjects: list[GovDataSubjectType]
    linker_schemas: list[str]


@strawberry.type
class DomainType:  # REQ-533, REQ-609
    id: str
    description: str
    # REQ-2219 (amended 2026-11-24): what its Steward field names, people and roles as entered:
    # what a page shows of its stewards. Rights come from the people holding the rows (stewards).
    steward_field: OwnerFieldType
    graphql_alias: str | None = None
    # REQ-1363: the domain this one sits under; None = no parent. A role that lists the parent
    # reaches this domain too.
    parent_domain_id: str | None = None
    # REQ-609, REQ-2219 (amended 2026-11-23): its stewards, people by user id, each holding a
    # domain_steward row naming the domain itself. Empty: none of its own.
    stewards: list[str] = strawberry.field(default_factory=list)
    # REQ-1363: the people it answers to -- a row naming it or a domain above it covers it.
    # Empty: the domain is pending (REQ-609), unless it is a system domain.
    effective_stewards: list[str] = strawberry.field(default_factory=list)
    # domain_policy.system_like_domain_ids() -- auto-generated, preserved across
    # config replace-mode reloads, never a target an end user picks for their own tables. Was
    # entirely absent from this type, so every domain picker in the UI (KaggleFormSection's
    # included) had no way to exclude them -- confirmed live, both still listed on a real domain
    # dropdown.
    is_system: bool = False


@strawberry.type
class ListedNamesType:  # REQ-2153: a listed table's names, and nothing more
    domain_id: str
    table_name: str
    column_names: list[str]


@strawberry.type
class DataProductType:  # REQ-1634, REQ-1660
    id: str
    domain_id: str
    name: str
    # REQ-2219 (amended 2026-11-23): the people who own it, by user id: those whose
    # data_product_owner entitlement row names it (provisa.entitlements.owners).
    owners: list[str] = strawberry.field(default_factory=list)
    team_role: str | None = None
    purpose: str = ""
    limitations: str = ""
    usage: str = ""
    version: str | None = None
    support: str | None = None
    # REQ-1635: the support contact (email or URL) a catalog listing requires.
    support_contact: str | None = None
    custom_properties: JsonScalar
    # REQ-2118: when the product was created (ISO 8601), its ODPS productCreatedTs; read-only.
    created_at: str
    # REQ-2180: how fresh every contract of the product promises its data (seconds a read may
    # trail its source); None: each dataset's own.
    freshness: int | None = None
    # REQ-1634 STATUS: draft, live, deprecated or retired; changed only by its actions.
    status: str = "draft"
    status_reason: str | None = None
    retire_on: str | None = None  # ISO date: a deprecated product's planned retirement
    status_by: str | None = None
    status_at: str | None = None
    successor_id: str | None = None
    successor_name: str | None = None
    findings: int = 0  # REQ-2146: how many To Review findings the product has
    # REQ-1634: the product's members, many-to-many; set with setDataProductMembers.
    table_ids: list[int] = strawberry.field(default_factory=list)
    command_names: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class DataProductFindingType(ClientText):  # REQ-2146
    kind: str
    code: str
    message: str
    params: JsonScalar


@strawberry.type
class DataProductFindingsType:  # REQ-2146
    product_id: str
    findings: list[DataProductFindingType]


@strawberry.type
class TagParamValueType:  # REQ-1467
    value: str
    description: str


@strawberry.type
class LibraryCitationType:  # REQ-2208
    """A citation of a reference library document, or a section of it named by its heading or,
    when it has none, its page. ``heading_path`` is the headings the section sits under, outermost
    first (REQ-2389). ``text_sha256`` is of the section's text when it was cited; the
    document's title and source are kept, so the citation outlives the document. ``state`` is
    "current", "drifted" (the section's text changed) or "broken" (the section or the document is
    gone); ``needs_review`` is any but current."""

    document_id: int | None
    document_title: str
    document_source: str
    section_heading: str | None
    section_page: int | None
    text_sha256: str
    cited_by: str | None
    cited_at: str
    state: str
    needs_review: bool
    heading_path: str | None


@strawberry.type
class TagType:  # REQ-1373, REQ-1375
    id: str
    description: str
    applies_to: list[str]
    is_system: bool
    reason_policy: str = "optional"  # hidden | optional | required
    expires_policy: str = "optional"
    # REQ-1443: computed from the object's own registration, so it is read-only everywhere —
    # the picker must not offer it and assignTag refuses it.
    derived: bool = False
    # REQ-1467: "none" or "required". A required parameter is assigned as "{id}:{value}" and
    # the value must be one of param_values — the list is closed, because an open one would
    # accept "entity:custmoer" and the misspelt type then reads downstream as absence.
    param_policy: str = "none"
    sensitive: bool = False  # REQ-1943: the Sensitive data option
    param_values: list[TagParamValueType] = strawberry.field(default_factory=list)
    # REQ-2208: each assignment must cite a library document or section (a gap when it does not).
    requires_citation: bool = False
    # REQ-2208 (THE TAGS REPORT): required on every object of the kinds applies_to lists.
    required: bool = False
    # REQ-2208 (A TAG IS OFFERED BY DOMAIN): the domains whose objects it is offered on; none
    # names every domain, as a source's allowed_domains does.
    allowed_domains: list[str] = strawberry.field(default_factory=list)
    # REQ-1375: whether a derived column is given it: never | same_values | any_use.
    copy_to_derived: str = "never"
    # REQ-2208: the sections that define the tag, and whether one of them changed or is gone.
    citations: list[LibraryCitationType] = strawberry.field(default_factory=list)
    needs_review: bool = False


@strawberry.type
class TagAssignmentType:  # REQ-1377
    tag_id: str
    object_type: str  # one of models.TAG_OBJECT_TYPES
    source_id: str | None = None
    table_id: int | None = None
    column_name: str | None = None
    relationship_id: str | None = None
    command_name: str | None = None  # tracked function/webhook name
    product_id: str | None = None  # REQ-1634: the data product a "product" assignment is on
    term_id: int | None = None  # REQ-2145: the glossary term a "term" assignment is on
    # REQ-2208: the library document a "document" assignment is on, or a "section" one is in,
    # and that section's heading, or its page when it has none.
    document_id: int | None = None
    section_heading: str | None = None
    section_page: int | None = None
    table_ref: str | None = None  # qualified "source.schema.table" for table/column targets
    reason: str | None = None  # required for 'deprecated'
    expires_on: str | None = None  # ISO date; planned removal for 'deprecated'
    # REQ-2094: purpose, bases and review-by date, and who decided it, when and on what evidence.
    why: JsonScalar | None = None
    # REQ-2208: the row rule (its id), role or metric the tag is on.
    rls_rule_id: int | None = None
    role_id: str | None = None
    metric_name: str | None = None
    agent_name: str | None = None  # REQ-2465
    domain_id: str | None = None  # REQ-1375 (amended 2026-12-08): a "domain" assignment's
    # REQ-2208 (CITATIONS PER ASSIGNMENT): the assignment's canonical key, its own citations, whether
    # one of them changed or is gone, and whether it lacks the citation its tag requires.
    object_key: str | None = None
    citations: list[LibraryCitationType] = strawberry.field(default_factory=list)
    needs_review: bool = False
    citation_gap: bool = False


@strawberry.type
class ColumnDependentType:  # REQ-1484
    """One artifact referencing a column the administrator is about to rename or drop."""

    kind: (
        str  # view | mv | metric | metric_view | rls | dq_contract | relationship | glossary | ...
    )
    name: str  # the artifact's addressable name
    detail: str  # how it references the column
    breaks_on: str  # "rename" (authored against the exposed name) | "remove" (physical ref)


@strawberry.type
class ColumnDependentsType:  # REQ-1484
    column_name: str
    dependents: list[ColumnDependentType]


@strawberry.type
class WritePresetType:  # REQ-2074
    column: str
    source: str  # session | literal | now
    name: str | None = None
    value: str | None = None


@strawberry.type
class WriteGrantType:  # REQ-2074
    """What one role may write to the table by one operation. ``rows`` / ``check`` null: the
    role's read row filter on the table."""

    role: str
    operation: str
    columns: list[str]
    rows: str | None
    check: str | None
    presets: list[WritePresetType]
    why: JsonScalar | None = None  # REQ-2094: why the grant is what it is, who decided it and when


@strawberry.type
class UniqueConstraintType:  # REQ-1093
    name: str
    columns: list[str]


@strawberry.type
class ComputedColumnType:  # REQ-2378
    name: str
    expression: str
    # The type of its value, derived from its expression and the columns it reads; null where
    # they do not tell it.
    data_type: str | None
    pii_term: str | None  # REQ-2145: the term it carries pii through, as a stored column's


@strawberry.type
class LiveOutputConfigType:  # REQ-565
    type: str  # "sse" | "kafka"
    topic: str | None = None
    key_column: str | None = None
    bootstrap_servers: str | None = None
    role: str | None = None  # REQ-286: the role a Kafka output publishes as


@strawberry.type
class LiveKafkaParamsType:  # REQ-813
    topic: str
    format: str = "json"
    key_column: str | None = None
    landing_time_column: str | None = None  # REQ-813 (amended 2026-10-21)


@strawberry.type
class LiveDeliveryConfigType:  # REQ-565, REQ-813
    strategy: str = "poll"  # poll | native | debezium | kafka
    watermark_column: str | None = None
    poll_interval: int = 10
    kafka: LiveKafkaParamsType | None = None
    query_id: str | None = None
    outputs: list[LiveOutputConfigType] = strawberry.field(default_factory=list)


@strawberry.type
class DeltaConfigType:  # REQ-874
    """A table's incremental-reload (delta) declaration, as the table form reads it back. The
    cursor field is the table's ``watermark_column``."""

    query: str | None = None  # source-native delta query; None = generated for a SQL source
    apply: str = "upsert"  # upsert | append
    deletes: str = "none"  # none | tombstone
    tombstone_column: str | None = None
    rebuild_every: int | None = None  # seconds between whole rebuilds; None = never on a clock


@strawberry.type
class RefreshPolicySummaryType:  # REQ-1143
    """Server-derived plain-English summary of a table's effective refresh/serving policy, computed
    per (source, engine) from the same resolution the planner uses. ``serving`` ∈
    live|scheduled|cache|frozen; ``warning`` is a non-null misconfiguration note."""

    text: str
    serving: str
    warning: str | None = None


@strawberry.type
class ImplicitMeasureType:  # REQ-1360: metadata-only Kimball measure annotation
    column: str
    agg_funcs: list[str]


@strawberry.type
class RoleTtlType:  # REQ-1907
    role: str
    ttl: int


@strawberry.type
class ApprovalHookStatusType:  # REQ-204, REQ-247
    """What the table and source forms say beside the approval flag: whether the deployment has an
    approval hook configured (a flag set without one is kept for when it has), and whether the
    hook's scope is every table, flagged or not."""

    configured: bool
    covers_all: bool


@strawberry.type
class RootFieldsType:  # REQ-194, REQ-627
    """The custom root fields a table served in a Hasura preset is read by, each served under
    that exact name; null = the name composed from the table's root field."""

    select_by_pk: str | None = None
    select_aggregate: str | None = None


@strawberry.type
class PagingType:  # REQ-318
    """A table's paging as declared (provisa.core.paging): a paged REST endpoint's type and
    parameters, or a connection table's row bound. Unset fields are null."""

    type: str | None = None
    cursor_field: str | None = None
    cursor_param: str | None = None
    page_param: str | None = None
    page_size_param: str | None = None
    page_size: int | None = None
    max_pages: int | None = None
    max_rows: int | None = None
    rows_field: str | None = None  # REQ-316: where a REST answer's rows are


def _sql_address_of(table_id: int) -> tuple[str, str] | None:  # REQ-2361
    """Table ``table_id``'s SQL schema and name as the published build's names table names them
    (REQ-194, ONE NAMES TABLE PER MODEL VERSION: the UI reads saved objects' names from it). None
    when the build names no such table (mid-startup, or the table is not served), as
    graphql_field_name and dq_dataset say: a name the table lacks does not exist."""
    from provisa.api.app import state

    names = state.names_table
    if names is None:
        return None
    try:
        return names.sql_address(table_id)
    except KeyError:
        return None


@strawberry.type
class QualityCheckerType:  # REQ-1443
    """A data-quality checker table whose contract scans a table, and its last scan."""

    table_id: int
    table_name: str
    source_id: str
    # pass | fail | warn | error | skipped: the last scan's worst check; null before a first scan.
    outcome: str | None
    # When the last scan ran (ISO 8601, UTC); null before a first scan.
    scan_time: str | None


@strawberry.type
class RegisteredTableType:  # REQ-013, REQ-014, REQ-016, REQ-135
    id: int
    # REQ-2307: the version it was read at; updateTable sends it back (TableInput.version).
    version: int
    source_id: str
    domain_id: str
    schema_name: str
    table_name: str
    # The data writes the table's source can take — insert, update, delete — as the write
    # admission and the write surfaces apply them (executor/write_capability.py).
    write_ops: list[str]
    alias: str | None
    description: str | None
    cache_ttl: int | None
    replicate: int | None  # REQ-826: NULL = inherit source
    region: str | None  # REQ-1921: where its data lives; null = no region
    # REQ-1921: out of production until put back -- itself (withdrawTable / putBackTable), and
    # its source (withdrawSource / putBackSource). Listed only to a caller who may preview it.
    withdrawn: bool
    source_withdrawn: bool
    row_materialize: bool  # REQ-1865: replicated row by row, fetched by key as statements ask
    load_protected: bool | None  # REQ-1141: NULL = inherit source
    off_peak_window: str | None  # REQ-1141: per-table window override
    off_peak_tz: str | None  # REQ-1141: per-table window zone override
    gql_naming_convention: str | None
    watermark_column: str | None
    columns: list[TableColumnType]
    # REQ-413: when the table was registered (ISO 8601).
    registered_at: str
    # REQ-2074: null for a caller without view_governance, as a column's grant lists are.
    write_grants: list[WriteGrantType] | None = None
    unique_constraints: list[UniqueConstraintType] = strawberry.field(
        default_factory=list
    )  # REQ-1093
    # REQ-2378: its computed columns, each a scalar SQL expression over the row's own columns.
    computed_columns: list[ComputedColumnType] = strawberry.field(default_factory=list)
    # REQ-1375 (amended 2026-12-30): the tags its derived columns were given of the columns they
    # come from, one since taken off among them; withheld as masks_copied_from is.
    copied_tags: list[CopiedTagType] | None = strawberry.field(default_factory=list)
    api_endpoint: str | None = None
    # Why the table's OpenAPI source names no endpoint: its document could not be read.
    api_endpoint_error: str | None = None
    # REQ-1907: operator-set role -> TTL seconds (effective = max(cache_ttl, ttl)); empty = none.
    role_ttl: list[RoleTtlType] = strawberry.field(default_factory=list)
    # REQ-194, REQ-627: the custom root fields a Hasura import kept, edited in the table form.
    root_fields: RootFieldsType = strawberry.field(default_factory=RootFieldsType)
    # REQ-2451: the log the table holds: {kind, describes, mapping}; null = none of its own.
    log: JsonScalar | None = None
    # REQ-318: what reads the table page by page ("endpoint" | "connection"), null when nothing
    # does; its declared paging; and the operator's graphql_remote.max_rows a connection table's
    # own bound may only lower.
    paging_kind: str | None = None
    pagination: PagingType | None = None
    paging_ceiling_rows: int | None = None
    view_sql: str | None = None
    # REQ-2426: why the view's SQL is not shown to the caller (it reads data outside their
    # access), null when it is shown or the table is no view. A form leaves view_sql out of its
    # save when it is set, so the stored definition is kept.
    view_sql_withheld: str | None = None
    view_metrics: ViewMetricsType | None = None  # REQ-1318: metric-composed view spec
    # REQ-2281: what writes the view's SQL, which is changed there; null for a view of one's own.
    generated_from: ViewGeneratorType | None = None
    # REQ-1443: the data-quality contract this table's rows are the scan results of, verbatim.
    dq_contract: str | None = None
    # REQ-1934: the Data Profiler source this table is a member of.
    profiler_source_id: str | None = None
    # REQ-1670: the Cypher a neo4j table runs (from its persisted api_endpoints row).
    query_template: str | None = None
    # REQ-788: one logical table over a glob of files; source_file_column names an optional column
    # carrying each row's file path. None = a single-file table.
    file_glob: str | None = None
    source_file_column: str | None = None
    # REQ-1954: a ServiceNow table's import set (the staging table its inserts go through).
    import_set: str | None = None
    # REQ-2061: the arguments its source takes, fixed by name for every read ({} = none).
    arguments: JsonScalar | None = None
    # REQ-2062: the predicate over its own columns its replica's rows pass (None = every row).
    landing_filter: str | None = None
    # REQ-2224: what a read does with nothing landed (None: the request timeout applies).
    read_wait: int | None = None
    freshness_gate: bool | None = None  # REQ-860: NULL = inherit source
    change_signal: str | None = None  # REQ-929: override source change signal; None = inherit
    probe_query: str | None = None  # REQ-929: source-native freshness probe
    probe_type: str | None = None  # REQ-982: input-probe method; None = resolve per source class
    freshness_command: str | None = None  # REQ-858: the command its freshness is asked of

    @strawberry.field
    async def freshness_unknown(self) -> str | None:  # REQ-858
        """Why the table's freshness is unknown: what its freshness command failed with when it was
        last called. None when it answered, or when the table names no command."""
        if self.freshness_command is None:
            return None
        from provisa.api.app import state
        from provisa.federation.freshness_command import last_error

        return await last_error(
            state, (self.source_id, self.schema_name, self.table_name), self.freshness_command
        )

    materialize: bool = False
    mv_refresh_interval: int = 300
    mv_debounce_quiet: float = 0.0  # REQ-963: seconds of quiet before firing; 0 = real-time
    mv_debounce_max_delay: float = 5.0  # REQ-963: staleness cap under continuous churn
    push_debounce_quiet: float = 0.0  # REQ-1733: kafka/websocket CDC landing debounce
    push_debounce_max_delay: float = 5.0  # REQ-1733: staleness cap under continuous message churn
    mv_consistency: str = (
        "shared"  # REQ-879: shared (fleet-coordinated) | distributed (per-instance)
    )
    mv_preprocess: str | None = None  # REQ-957: inline preprocess(rows, ctx) hook source
    mv_hold_on_failing_checks: bool = False  # REQ-2133: built-in preflight on failing checks
    # REQ-2109: the bitemporal declaration, all three or none.
    business_key: list[str] = strawberry.field(default_factory=list)
    valid_time: str | None = None
    recorded_time: str | None = None
    mv_persist: str = "replace"  # REQ-965: replace | append | upsert
    mv_primary_key: list[str] = strawberry.field(default_factory=list)  # REQ-970: row identity
    mv_incremental: bool = False  # REQ-969: incremental maintenance
    mv_rebuild_every: int | None = (
        None  # REQ-2249: whole rebuild interval of a view kept by @change
    )
    mv_calendar: str | None = None  # REQ-962: periodic-snapshot calendar (None = not periodic)
    mv_grain: str | None = None  # REQ-962/1168: nesting grain ("daily".."annual") or "3WE"/"LFR"
    mv_allowed_lateness: float = 0.0  # REQ-961: seal-deadline slack (s)
    mv_expected_events: list[str] | None = None  # REQ-961: preflight freshness contract
    mv_business_day_grain: bool = False  # REQ-962: gate windows to business days
    modeling_role: str | None = None  # REQ-1320: "dimension" | "fact" | None
    modeling_history: str | None = None  # REQ-1320: "scd2" | "snapshot" | None
    # REQ-1443: what the table already is, by core.derived_tags: never assigned, stored or edited.
    derived_tags: list[str] = strawberry.field(default_factory=list)
    # REQ-1634: the products the table is a member of; read through the product_ids resolver.
    stored_product_ids: strawberry.Private[list[str] | None] = None
    # What the fields resolved below read beside the row, shared by the tables of one listing.
    reads: strawberry.Private[TableReads] = strawberry.field(default_factory=TableReads)
    enable_aggregates: bool = False
    enable_group_by: bool = False
    approval_hook: bool = False  # REQ-204: the approval hook is asked for it
    mdm_mapping: bool = False  # REQ-2281: entity builds read it as an MDM's crosswalk
    can_deploy_to_db: bool = False
    live: LiveDeliveryConfigType | None = None
    delta: DeltaConfigType | None = None  # REQ-874: incremental-reload declaration
    # REQ-1360: metadata-only, discoverability annotations derived from the same
    # numeric/comparable classification build_agg_fields_type uses (REQ-196). Never
    # governed/reusable — that stays exclusively the named `metrics:` path (REQ-1319).
    implicit_measures: list[ImplicitMeasureType] = strawberry.field(default_factory=list)
    implicit_dimensions: list[str] = strawberry.field(default_factory=list)

    @strawberry.field
    async def refresh_policy_summary(self) -> RefreshPolicySummaryType | None:  # REQ-1143
        """The effective refresh/serving policy summary, DERIVED SERVER-SIDE from the same planner
        resolution (federate + resolve_refresh_policy) per (source, engine). Returns None when the
        federation engine is not yet available (startup); never re-derives the decision tree in the
        client. Resolved lazily — only clients that request the field pay for it."""
        from provisa.api.admin._refresh_summary import summarize_table_policy

        return await summarize_table_policy(self)

    @strawberry.field
    async def incremental_option(self) -> IncrementalOptionType:  # REQ-2249
        """Whether the view's incremental setting may be on. A view calling a code command may be
        kept incrementally only through its resolver's @change function for it; any other table
        is not judged here (available)."""
        from provisa.api.app import state
        from provisa.mv.change_refresh import code_call, incremental_option

        called = code_call(self.view_sql, state.tracked_functions) if self.view_sql else None
        if called is None:
            return IncrementalOptionType(available=True)
        option = await incremental_option(state, called[0], self.table_name)
        return IncrementalOptionType(
            available=option.available, code=option.code, reason=option.reason
        )

    @strawberry.field
    def time_travel(self) -> str | None:  # REQ-1163
        """How the relation travels in time: "bitemporal" (it takes as_of and as_recorded),
        "snapshot" (an Iceberg or Delta table: as_recorded alone), "history" (an ontology table,
        REQ-2401: as_of alone), or null (it keeps no versions).
        The SQL explorer's time pickers write the arguments on exactly these relations."""
        row = {
            "id": self.id,
            "source_id": self.source_id,
            "domain_id": self.domain_id,
            "schema_name": self.schema_name,
            "table_name": self.table_name,
            "view_sql": self.view_sql,
        }
        return self.reads.travel_kind(row)

    @strawberry.field
    def graphql_field_name(self) -> str | None:  # REQ-1634: GraphQL Queries panel
        """This table's root query field name in the compiled data-plane GraphQL schema, so the
        Data Product GraphQL Queries panel can build a runnable example query without duplicating
        provisa.compiler.naming.generate_name's domain-wide uniqueness algorithm client-side.
        None when no role's compiled schema currently exposes this table (e.g. mid-startup)."""
        return self.reads.field_names.get((self.domain_id, self.schema_name, self.table_name))

    @strawberry.field
    def sql_schema(self) -> str | None:  # REQ-2361
        """The SQL schema a statement names this table in, from the names table; None when the
        published build names no such table."""
        address = _sql_address_of(self.id)
        return address[0] if address is not None else None

    @strawberry.field
    def sql_name(self) -> str | None:  # REQ-2361
        """This table's SQL name in its schema, from the names table; None when the published
        build names no such table."""
        address = _sql_address_of(self.id)
        return address[1] if address is not None else None

    @strawberry.field
    def product_ids(self) -> list[str]:  # REQ-1634, REQ-1443 PRODUCT ASSIGNMENT
        """The data products this table is a member of, any number, in id order; read-only here --
        a product's members are set on the product (setDataProductMembers). A checker table's are
        its own, as any member's are: the products whose owners control the check."""
        return list(self.stored_product_ids or [])

    @strawberry.field
    def dq_dataset(self) -> str | None:  # REQ-1443
        """This table as a data-quality contract dataset — the pgwire names a checker scans
        (provisa.dq.contract.meta_dataset over the compiled TableMeta, REQ-641), so the dataset
        picker never rebuilds them client-side. None when no role's compiled context exposes this
        table (e.g. mid-startup)."""
        return self.reads.datasets.get(self.id)

    @strawberry.field
    async def quality_checkers(self, info: strawberry.Info) -> list[QualityCheckerType]:  # REQ-1443
        """The checker tables whose contracts scan this table, as the caller's catalog lists
        them, each with its last scan's outcome. A contract scans a table by its dataset
        (dq_dataset), read from the contract by the checker's own parser; a table no role's
        compiled context exposes has no dataset, so no contract can name it."""
        dataset = self.reads.datasets.get(self.id)
        if dataset is None:
            return []
        scope = self.reads.scope(info)
        found = await self.reads.checkers.load(dataset)
        return [
            QualityCheckerType(
                table_id=c["table_id"],
                table_name=c["table_name"],
                source_id=c["source_id"],
                outcome=c["outcome"],
                scan_time=c["scan_time"].isoformat() if c["scan_time"] else None,
            )
            for c in found
            if scope.lists_table(c["table_id"])
        ]


@strawberry.type
class MaskSpecType:  # REQ-2059: how a mask entry masks the value
    type: str  # regex | constant | truncate
    pattern: str | None = None
    replace: str | None = None
    value: JsonScalar | None = None  # a constant's value, as typed (a number stays a number)
    precision: str | None = None


@strawberry.type
class MaskEntryType:  # REQ-2059: one entry of a column's ordered mask list
    to: list[str] | None = None  # grant entries, composites included; None: every other reader
    mask: MaskSpecType | None = None  # None: the readers it is for read the column unmasked
    why: JsonScalar | None = None  # REQ-2094: why the entry is what it is


@strawberry.input
class MaskSpecInput:  # REQ-2059
    type: str
    pattern: str | None = None
    replace: str | None = None
    value: JsonScalar | None = None
    precision: str | None = None


@strawberry.input
class MaskEntryInput:  # REQ-2059
    to: list[str] | None = None  # None: every other reader, the list's last entry (REQ-2153)
    mask: MaskSpecInput | None = None
    why: JsonScalar | None = None  # REQ-2094: the reason, purpose, bases and review-by date given


def mask_entry_types(masks: list[dict]) -> list[MaskEntryType]:
    """A stored mask list (REQ-2059) as the admin API answers it."""
    return [
        MaskEntryType(
            to=None if e.get("to") is None else list(e["to"]),
            mask=None if e["mask"] is None else MaskSpecType(**e["mask"]),
            why=e.get("why"),
        )
        for e in masks
    ]


def mask_entries_of(masks: list[MaskEntryInput]) -> list[dict]:
    """A mask list as sent (REQ-2059), as the model takes it."""
    return [
        {
            "to": None if e.to is None else list(e.to),
            "mask": None
            if e.mask is None
            else {
                "type": e.mask.type,
                "pattern": e.mask.pattern,
                "replace": e.mask.replace,
                "value": e.mask.value,
                "precision": e.mask.precision,
            },
            **({"why": e.why} if e.why else {}),  # REQ-2094
        }
        for e in masks
    ]


@strawberry.type
class TableColumnType:  # REQ-040, REQ-041, REQ-393, REQ-399
    id: int
    column_name: str
    # Grant lists and mask settings are null for a caller without view_governance (REQ-1134,
    # REQ-1958): null is "not shown to you", an empty list is "granted to nobody / everybody".
    visible_to: list[str] | None
    masks: list[MaskEntryType] | None  # REQ-2059: the ordered mask list
    alias: str | None
    computed_sql_alias: str
    computed_gql_alias: str  # REQ-1634: this column's field name in the compiled GraphQL schema
    description: str | None
    data_type: str | None = None
    # REQ-826: data_type while its size is one measured from the values and not declared, which
    # ColumnInput.declareSize declares as it stands; null for any other column.
    measured_type: str | None = None
    # REQ-2171: the subtype the column was registered as; data_type is its base.
    subtype: str | None = None
    native_filter_type: str | None = None
    # Whether the source requires a value for this parameter; None where it is not recorded.
    native_filter_required: bool | None = None
    # REQ-1986: a steward made the parameter required for the table.
    required_by_steward: bool = False
    # REQ-1739: dot-notation JSON extraction path for an `ingest` push source's column mapping
    # (provisa/ingest/router.py's `_extract_row`) — already a DB column and a core Column model
    # field, just never surfaced through this GraphQL type, so the table editor couldn't read it.
    path: str | None = None
    # REQ-421, REQ-2000: the column is an embedding of this registered model -- what a similarity
    # search over it and a text written to it are embedded by.
    embedding: bool = False
    embedding_model: str | None = None
    # REQ-1922: the source columns (schema.table.column) whose masks, and whose hidden roles, a
    # materialized view's column started with; both are the view's own, for its owner to change.
    # Null to a caller not shown the masks.
    masks_copied_from: list[str] | None = strawberry.field(default_factory=list)
    readers_copied_from: list[str] | None = strawberry.field(default_factory=list)
    is_primary_key: bool = False
    is_foreign_key: bool = False
    is_alternate_key: bool = False
    # REQ-2141 (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): a view's column projecting a
    # key of the one table it reads unchanged (dim_pet.id from pets.id) is a key of the view,
    # derived from its lineage (provisa.core.class_identifiers.projected_keys).
    is_projected_key: bool = False
    scope: str = "domain"
    # REQ-1360: metadata-only discoverability flags — set when the owning table has
    # enable_aggregates/enable_group_by AND this column is eligible per the same
    # classification build_agg_fields_type (REQ-196) already applies.
    is_implicit_measure: bool = False
    is_implicit_dimension: bool = False
    domain_id: str | None = None
    # REQ-1908: epoch-number storage unit ("s" | "ms" | "us") of a temporal column; null otherwise.
    epoch_unit: str | None = None
    # REQ-1494: the column's kind of fake as declared, and whether it is stable.
    fake: str | None = None
    fake_stable: bool = False
    # REQ-1494: the portable definition version a stable fake is pinned to; set when saved.
    fake_stable_version: int | None = None
    # REQ-1494, REQ-1939: the column's synthetic rule, laid over its fake for generation only.
    synthetic_rule: str | None = None
    # REQ-2094: why the fake and synthetic rule are what they are, with who decided and when.
    fake_why: JsonScalar | None = None
    # REQ-1494: the column is tagged pii.
    is_pii: bool = False
    # REQ-2145: the glossary term the column is pii through, when it is; None when the column is
    # tagged itself or is not pii.
    pii_term: str | None = None


@strawberry.type
class InstanceApiType:  # REQ-1954
    """One of the APIs a ServiceNow instance publishes, and whether its source's companion OpenAPI
    source offers it."""

    namespace: str
    name: str
    route: str
    description: str
    scripted: bool
    added: bool


@strawberry.type
class CompanionImportSetType:  # REQ-1954
    """An import set added to a ServiceNow source's companion: its staging table and the table its
    transform map writes into."""

    staging: str
    table: str


@strawberry.type
class ReverseAliasSuggestionType:  # REQ-2361, REQ-194
    """The aliases the naming authority suggests for the reverse of a relationship
    (naming.suggest_reverse_rel_alias): its GraphQL alias and its Cypher alias."""

    graphql_alias: str
    cypher_alias: str


@strawberry.type
class ImportSetType:  # REQ-1954
    """One of a ServiceNow instance's active transform maps into a table: its name, and the import
    set (staging table) a table bound to it takes its inserts through."""

    name: str
    import_set: str


@strawberry.type
class RoutineOutputType:  # REQ-205
    name: str
    type: str  # IR type name, as a command's output columns are declared (REQ-1159)


@strawberry.type
class AvailableTableType:  # REQ-533
    name: str
    comment: str | None
    # REQ-1954: the heading the Register Table list shows the table under, where its source
    # groups its tables (a ServiceNow table's theme); None lists it ungrouped.
    group: str | None = None
    # REQ-1924: its source says nothing of what its rows hold, so the steward declares its
    # columns when registering it.
    columns_declared: bool = False
    # REQ-318: what would read the table page by page once registered ("endpoint" |
    # "connection"), and the paging its source suggests, for the steward to accept or edit.
    paging_kind: str | None = None
    pagination: PagingType | None = None
    paging_ceiling_rows: int | None = None  # graphql_remote.max_rows, for a connection table
    # REQ-1986: the parameters a read of it must give (path parameters, required arguments), by
    # the name a caller gives each; the picker lists a table with any apart, as a lookup.
    required_parameters: list[str] = strawberry.field(default_factory=list)
    # REQ-1986 (amended 2026-12-08): an operation offered as a command that is a read of its
    # source, registered only under the source's name for it; the Commands page fills that name
    # in and it cannot be edited.
    source_read: bool = False
    # REQ-205: a database routine's OUT and INOUT values, which the Commands form fills in as the
    # command's output columns. Empty for a routine that lists none, and for anything else.
    outputs: list[RoutineOutputType] = strawberry.field(default_factory=list)
    # Whether the routine has OUT or INOUT values, listed in ``outputs`` or not: a cursor's columns
    # are in no catalog. The form warns when a save would answer none of them.
    gives_values: bool = False


@strawberry.type
class CrawledColumnType:  # REQ-1785
    name: str
    type: str
    nullable: bool


@strawberry.type
class CrawledTableType:  # REQ-1785
    name: str
    columns: list[CrawledColumnType]


@strawberry.type
class CrawledFileType:  # REQ-1785
    name: str
    path: str
    type: str
    tables: list[CrawledTableType]


@strawberry.type
class CrawlResultType:  # REQ-1785
    path: str
    total_files: int
    total_tables: int
    discovered: list[CrawledFileType]


@strawberry.type
class CombinedFileType:  # REQ-788
    """One file a combined table reads, relative to its source's directory, and the listed table
    it is."""

    file: str
    table: str


@strawberry.type
class FileColumnsDifferType(ClientText):  # REQ-788
    """A file whose columns differ from the others': what it lacks, what it adds, or why it could
    not be read."""

    file: str
    missing: list[str]
    extra: list[str]
    error: str | None = None


@strawberry.type
class FileGlobPreviewType:  # REQ-788
    """One table over many files, before it is registered: its glob, the files it reads, the
    columns they share, the files that differ, and the files a derived glob adds to those picked."""

    glob: str
    files: list[CombinedFileType]
    shared_columns: list[str]
    differing: list[FileColumnsDifferType]
    extra_files: list[str]
    unmatched_tables: list[str]
    reference_table: str | None = None


@strawberry.type
class KaggleDatasetType:  # REQ-1783
    """One Kaggle datasets/list search result — the token-gated picker's row shape (ref/id,
    title, subtitle). Deliberately separate from AvailableTableType/AvailableSchema: those back
    the fixed-schema-picker pattern (a source's OWN catalog), whereas this backs a live search
    over Kaggle's entire public dataset catalog."""

    ref: str  # "owner/dataset-slug", passed to stageKaggleDataset — no Source stores it directly
    title: str
    subtitle: str


@strawberry.type
class KaggleStageResultType(ClientText):  # REQ-1780/1781/1782
    """A staged dataset bundle, ready to register as ONE `files`-type Source pointed at
    `directory` (Amended 2026-09-19: was one plain csv/parquet Source PER FILE — see
    KaggleStageResultType's history in requirements.yaml for why that changed). v1 scope:
    CSV/Parquet only; a SQLite/.db-bearing bundle is rejected whole (success=False)."""

    success: bool
    message: str
    directory: str  # local directory path — becomes SourceInput.path verbatim (type "files")
    suggested_source_id: str


@strawberry.type
class TextColumnProposalType:  # REQ-2282
    """What a sample of a table being registered says of one of its text columns."""

    name: str
    # Whether its values read as prose, and whether registration ticks it natural_language: a
    # table with no key has nothing ticked.
    prose: bool
    ticked: bool
    # prose | prose_by_name | sensitive | short_type | too_few | few_words | repeats | not_language
    reason: str
    # The values judged, their median count of words and the share of them that differ; the last
    # two null where the column was not judged on its values.
    values: int
    words: float | None
    different: float | None
    # What the values are instead: a classification kind's label, or json, markup, address or code.
    found: str | None


@strawberry.type
class TextProposalType(ClientText):  # REQ-2282
    """What registering a table proposes for its text. Nothing is tagged by it: ColumnInput.tags
    states what is."""

    # sampled | source_declares (an application, whose connector supplies its tags) | not_read (no
    # reader takes a sample of the source) | failed (a registration's answer only: the table is
    # registered, its sample could not be read, and error says why)
    status: str
    error: str | None = None
    columns: list[TextColumnProposalType] = strawberry.field(default_factory=list)
    # The table's key. Empty: nothing of the table can be embedded until one is declared, and
    # suggested_key is the column the sample suggests.
    key: list[str] = strawberry.field(default_factory=list)
    suggested_key: str | None = None
    # Whether the source feeds its own changes. False: an edited text is followed only past a
    # column tagged nl_timestamp, and suggested_timestamp is the one the sample suggests.
    updates_followed: bool = False
    suggested_timestamp: str | None = None


@strawberry.type
class EmbeddingColumnEstimateType:  # REQ-2282
    """What one column of a table would have embedded: its texts that hold a character, and about
    how many input tokens they make (their characters over the estimate's characters a token)."""

    name: str
    texts: int
    tokens: int


@strawberry.type
class EmbeddingEstimateType:  # REQ-2282
    """What embedding a table's columns would take (amended 2026-12-12, ESTIMATE). The form sums
    the columns left ticked: their texts at per_second make the first run's time, their tokens at
    price_per_million_tokens its cost."""

    # counted (every row was counted) | estimated (the counts are the source's own estimate of the
    # table's rows, at the share of the rows counted that hold a text: counting them all would be
    # slow) | more_than (the table holds more than bound rows and its source keeps no estimate: the
    # counts are of its first bound rows) | not_read (no reader counts the table) | no_model (the
    # org has no embedding model: nothing is embedded)
    status: str
    columns: list[EmbeddingColumnEstimateType] = strawberry.field(default_factory=list)
    bound: int | None = None
    # The texts the org's model embeds a second, and whether its refreshes measured it; false: the
    # stated assumption before any has.
    per_second: float | None = None
    rate_measured: bool = False
    # USD a million input tokens; null: the model has no price set and no cost is shown.
    price_per_million_tokens: float | None = None
    # The org's embedding model, its service (the provider) and the host the text is sent to (null
    # for a provider's own address).
    model: str | None = None
    service: str | None = None
    service_host: str | None = None


@strawberry.type
class AvailableColumnType:  # REQ-533
    name: str
    data_type: str
    comment: str | None
    # REQ-2171: the subtype the column registers as, shown with its base (data_type); sent back
    # with the column it describes.
    subtype: str | None = None
    native_filter_type: str | None = None
    # Whether the source requires a value for this parameter; None where it is not recorded.
    native_filter_required: bool | None = None
    is_primary_key: bool = False
    # REQ-1923 (amended 2026-12-12), REQ-1375: the tags the source supplies for the column, which
    # registering it applies; ColumnInput.suppliedTags keeps only some of them.
    supplied_tags: list[str] = strawberry.field(default_factory=list)
    # REQ-1982: where a document source's nested field is read from (dot notation); None for a
    # top-level field. REQ-2069: the field a Jira form's column reads; None for a fixed column.
    path: str | None = None
    # REQ-1965: the hidden attributes of a natively array/struct/map column, recorded with the
    # column at registration. Not part of the API: the registration form is not offered them.
    array_depth: strawberry.Private[int] = 0
    element_type: strawberry.Private[str | None] = None
    native_type: strawberry.Private[str | None] = None
    native_platform: strawberry.Private[str | None] = None
    # REQ-2320: the engine that listed the column; None where the source's own driver or reader did.
    listed_by: strawberry.Private[str | None] = None

    @strawberry.field
    def measured_type(self) -> str | None:
        """data_type when its size was measured from the values and not declared (REQ-826), which
        ColumnInput.declareSize declares as it stands; null for any other column."""
        from provisa.core.ir_types import measured_type

        return measured_type(self.data_type, self.native_type)


@strawberry.type
class RelationshipType:  # REQ-019, REQ-020, REQ-158, REQ-413
    id: str
    source_table_id: int
    target_table_id: int | None
    source_table_name: str
    source_domain_id: str
    target_table_name: str
    source_column: str
    target_column: str | None
    cardinality: str
    materialize: bool
    refresh_interval: int
    target_function_name: str | None
    function_arg: str | None
    # REQ-2371: identity, lookup, hierarchical or related -- the suggested kind until
    # relation_kind_confirmed says a steward confirmed or changed it. A generated entity
    # relationship carries none.
    relation_kind: str | None
    relation_kind_confirmed: bool
    # REQ-1531, REQ-020: the stored edge waits for a review: it reaches a domain that has not
    # reviewed it, or a column it joins on changed since it was last saved.
    needs_review: bool
    alias: str | None = None
    graphql_alias: str | None = None
    computed_cypher_alias: str | None = None
    # REQ-351, REQ-1586: the Cypher type the server serves this edge as, its stored effective name
    # (core.relationship_names). A client reads it; none derives it.
    cypher_type: str | None = None
    disable_cypher: bool = False
    # REQ-2141: the rows this edge joins are the same entity.
    same_entity: bool = False
    # REQ-1586: junction declaration. via_table_name names the associative table this edge
    # traverses; via_label_source names where the exposed Cypher type comes from. The ERD keys
    # its nodes by registered-table id, so it needs the id as well as the name (REQ-1588).
    via_table_id: int | None = None
    via_table_name: str | None = None
    via_source_column: str | None = None
    via_target_column: str | None = None
    via_type_column: str | None = None
    via_type_value: str | None = None
    via_label_source: str | None = None
    # REQ-1586 (amended 2026-11-22): the model type -- direct (a foreign key), junction (through a
    # junction table) or shared_dimension (both ends join the dimension's key) -- and the edge's
    # properties, the middle table's columns that are no key of the join (what Cypher serves).
    shape: str = "direct"
    properties: list[str] = strawberry.field(default_factory=list)
    # REQ-2099: the target's parameters this edge feeds, each from a source column.
    parameters: list["RelationshipParameterType"] = strawberry.field(default_factory=list)
    # REQ-2249: the code resolver set this edge belongs to; changed and retired only through it.
    code_resolver: str | None = None
    # REQ-1921: withdrawn while an end (or its junction) is withdrawn or retired -- derived, in no
    # compiled graph. Listed only when asked for, to a caller who may preview those ends.
    withdrawn: bool = False
    # REQ-2281: made by the schema build from the entities' groundings, stored nowhere: read here,
    # never edited or deleted.
    generated: bool = False

    @strawberry.field
    def auto_suggested(self) -> bool:
        return self.id.startswith("fk__")

    @strawberry.field
    def physical_name(self) -> str | None:  # REQ-471, REQ-1417
        """The relationship's API name — what ?include= and gRPC's include take.

        Derived by the naming authority, never by a client transliterating the GraphQL alias's
        casing: the convention is server configuration, so only the server can answer this.
        """
        from provisa.api.jsonapi.naming import physical_rel_name

        return physical_rel_name(self.graphql_alias) if self.graphql_alias else None


@strawberry.type
class LlmLimitType:  # REQ-1174
    """An LLM spend limit: an amount of tokens, or of USD at polly.model_prices."""

    amount: float
    unit: str  # tokens | usd


@strawberry.type
class LlmWindowsType:  # REQ-1174
    """The rolling windows a role's LLM spend is held to; None: that window is not set."""

    hour: LlmLimitType | None = None
    day: LlmLimitType | None = None
    week: LlmLimitType | None = None
    month: LlmLimitType | None = None


@strawberry.type
class RoleRateLimitType:  # REQ-1174
    """Per-role rate + query-complexity limits (None = unlimited on that dimension), and the
    role's LLM budget: its per-call cap and rolling windows."""

    requests_per_second: int | None = None
    max_query_complexity: int | None = None
    max_query_time_ms: int | None = None
    llm_call_cap: LlmLimitType | None = None
    llm_windows: LlmWindowsType | None = None


@strawberry.type
class SessionVarType:  # REQ-1682: one of a role's constant session values
    name: str
    value: str


@strawberry.type
class RoleType:  # REQ-042
    id: str
    # REQ-2080: what the role is for. Shown to everyone who sees the role: it explains, it grants
    # nothing.
    description: str
    # Null for a caller who neither holds user_management nor holds the role itself: a role's
    # definition is the right-holder's, and everyone else sees only that it exists.
    capabilities: list[str] | None
    domain_access: list[str] | None
    demonstrated: list[str] | None = strawberry.field(default_factory=list)  # REQ-1602
    # REQ-2155: what the role holds -- its own capabilities and every ancestor's; null as
    # capabilities is. The client builds the caller's rights from it.
    effective_capabilities: list[str] | None = None
    # REQ-2155: the data domains and regions it holds, what its children may be given.
    effective_domains: list[str] | None = None
    effective_residency_values: list[str] | None = None
    rate_limit: RoleRateLimitType | None = None  # REQ-1174
    parents: list[str] = strawberry.field(default_factory=list)  # REQ-2155
    # REQ-2155: a standard role is Provisa's and locked: extended with child roles, never edited.
    standard: bool = False
    # REQ-1921: with data_residency, the region values its grant covers; null as capabilities is.
    residency_values: list[str] | None = strawberry.field(default_factory=list)
    # REQ-1682: the role's own constant session values, by name; null as capabilities is.
    session_vars: list[SessionVarType] | None = strawberry.field(default_factory=list)
    # REQ-2077: a grant of the role unused this many days is removed; null: never, or not shown.
    inactivity_days: int | None = None
    # REQ-2219: what a holder gets with no list, {kind: [identifier, ...]}; null as capabilities is.
    default_entitlements: JsonScalar | None = None


@strawberry.type
class OwnerFieldType:  # REQ-2219 (amended 2026-11-23)
    """What an object's Owner or Steward field names: people by user id, and roles by id (every
    holder of a role named is an owner or steward)."""

    people: list[str]
    roles: list[str]


@strawberry.type
class UserSummaryType:  # REQ-609/REQ-1634: resolves an owner/steward ref to the individuals it names
    user_id: str | None  # user_id and email: user_management only, null otherwise
    display_name: str | None = None
    email: str | None = None


@strawberry.type
class RLSRuleType:  # REQ-041, REQ-402, REQ-1679
    id: int
    table_id: int | None
    domain_id: str | None
    role_id: str
    filter_expr: str
    description: str  # REQ-2081: what the rule is for
    action_name: str | None = None  # REQ-1679
    tag_id: str | None = None  # REQ-1384: the rule applies to every table carrying this tag
    why: JsonScalar | None = None  # REQ-2094: reason, bases, review_on; who decided it and when
    # REQ-2188: what the rule narrows: any of R read, U update, D delete.
    rights: list[str] = strawberry.field(default_factory=lambda: ["R"])


# --- Input types for mutations ---


@strawberry.input
class PagingInput:  # REQ-318
    type: str | None = None
    cursor_field: str | None = None
    cursor_param: str | None = None
    page_param: str | None = None
    page_size_param: str | None = None
    page_size: int | None = None
    max_pages: int | None = None
    max_rows: int | None = None
    rows_field: str | None = None  # REQ-316: where a REST answer's rows are


@strawberry.input
class RoleTtlInput:  # REQ-1907
    role: str
    ttl: int


@strawberry.input
class RootFieldsInput:  # REQ-194, REQ-627
    """A table's custom root fields, the whole set: null = none set for that root field."""

    select_by_pk: str | None = None
    select_aggregate: str | None = None


@strawberry.input
class SourceCdcConfigInput:  # REQ-824
    bootstrap_servers: str
    topic_prefix: str
    schema_registry_url: str | None = None
    # REQ-1951: how the registry is reached. The password and the token are returned as the
    # vault references the row holds, never as credentials.
    schema_registry_auth: str = "none"
    schema_registry_username: str | None = None
    schema_registry_password: str | None = None
    schema_registry_token: str | None = None
    schema_registry_client_cert: str | None = None
    schema_registry_client_key: str | None = None
    schema_registry_ca: str | None = None
    consumer_group_id: str | None = (
        None  # REQ-931: None = inherit Provisa-level cdc_consumer_group_id
    )


def _json_object(block: str | None) -> dict | None:
    """``block`` as the object it writes; None when it writes none, which the save refuses."""
    if not block:
        return None
    try:
        held = json.loads(block)
    except ValueError:
        return None
    return held if isinstance(held, dict) else None


@strawberry.input
class SourceInput:  # REQ-012
    id: str
    type: str
    host: str = ""
    port: int = 0
    database: str = ""
    username: str = ""
    password: str = ""
    path: str | None = None
    description: str = ""
    allowed_domains: list[str] = strawberry.field(default_factory=list)
    mapping_json: str | None = None
    # Connection extras the standard args cannot carry — a warehouse's account/http_path, a
    # remote-schema override, an Exasol server-certificate fingerprint. The config path has always
    # been able to declare these (Source.federation_hints); this is the same channel through the
    # admin API, as a JSON object literal.
    federation_hints_json: str | None = None
    change_signal: str = "ttl"  # REQ-929: source default change signal
    load_protected: bool = False  # REQ-1141: scheduled-refresh-only load protection
    off_peak_window: str | None = None  # REQ-1141: "HH:MM-HH:MM" maintenance window
    off_peak_tz: str = "UTC"  # REQ-1141: IANA zone for the window
    # The "Load Management and Timeliness" panel's other settings (REQ-1909), carried by the same
    # create/update input as every other source field.
    cache_enabled: bool = True
    cache_ttl: int | None = None
    replicate: int | None = None  # REQ-826: None = Default; -1 never, N hot, 0 always
    # REQ-2109's rule for a source: the naming convention, which also has a mutation of its own
    # (updateSourceNaming), travels with the source, so the form's save is one mutation and one
    # schema rebuild. Left out (UNSET), a create inherits and an update keeps the stored one.
    gql_naming_convention: str | None = strawberry.UNSET
    # REQ-1921: the region the admin form starts this source's new tables in (None = the
    # connected one). Ignored by updateSource: it changes through setSourceRegion.
    region: str | None = None
    max_live_concurrency: int | None = None  # REQ-1909: None = no cap; else >= 1
    sentinel_path: str | None = None  # REQ-1148
    download_from: str | None = None  # REQ-2113
    # REQ-2113: a single-file CSV or Parquet source's table set up with it, live (REQ-1921), in
    # this domain, named and typed from the file as Register Table proposes it. Not stored on the
    # source.
    register_table_from_file: bool = False
    table_domain_id: str | None = None
    freshness_gate: bool = False  # REQ-860
    # REQ-204: the approval hook is asked for its every table. Left out (UNSET), a create has it off
    # and an update keeps the stored one; null is refused.
    approval_hook: bool | None = strawberry.UNSET
    cdc: SourceCdcConfigInput | None = None  # REQ-824: source-level CDC transport

    def note_secrets(self) -> None:
        """REQ-2087: every secret typed into the form is matched by central redaction from here
        on. Called by the mutation that takes the form, once its caller is known to hold the right
        it needs: the form of one who is refused leaves nothing behind."""
        from provisa.core.secrets import note_entered

        note_entered({"username": self.username, "password": self.password})
        for block in (self.mapping_json, self.federation_hints_json):
            fields = _json_object(block)
            if fields is not None:
                note_entered(fields)
        if self.cdc is not None:
            note_entered(vars(self.cdc))


@strawberry.input
class DomainInput:  # REQ-533, REQ-609
    id: str
    description: str = ""
    # REQ-2219 (amended 2026-11-23): the Steward field names people (user ids); saving writes
    # their domain_steward rows. None leaves them as they are.
    stewards: list[str] | None = None
    # REQ-2219 (amended 2026-11-23): the roles the Steward field names; every holder of each is a
    # steward. None leaves them as they are.
    steward_roles: list[str] | None = None
    graphql_alias: str | None = None
    parent_domain_id: str | None = None  # REQ-1363


@strawberry.input
class DataProductInput:  # REQ-1634
    id: str
    domain_id: str
    name: str
    # REQ-2219 (amended 2026-11-23): the people the Owner field names, by user id; saving writes or
    # ends their data_product_owner rows. Null leaves the owners as held: a client that does not
    # show the field (the dbt registration) does not unname anyone.
    owners: list[str] | None = None
    # REQ-2219 (amended 2026-11-23): the roles the Owner field names; every holder of each owns it.
    # Null leaves them as held.
    owner_roles: list[str] | None = None
    team_role: str | None = None
    purpose: str = ""
    limitations: str = ""
    usage: str = ""
    version: str | None = None
    support: str | None = None
    # REQ-1635: the support contact (email or URL) a catalog listing requires.
    support_contact: str | None = None
    # Nullable, default null: a default of `{}` on the JSON scalar cannot be printed as a GraphQL
    # default value, and the standard introspection query (which asks every input's defaultValue)
    # then answered with an error. Absent or null means no custom properties.
    custom_properties: JsonScalar | None = None
    # REQ-2180: how fresh every contract of the product promises its data, written once on the
    # product: seconds a read may trail its source; null: each dataset's own.
    freshness: int | None = None


@strawberry.input
class TagInput:  # REQ-1373
    id: str
    description: str = ""
    applies_to: list[str] = strawberry.field(default_factory=list)
    reason_policy: str = "optional"  # hidden | optional | required
    expires_policy: str = "optional"
    param_policy: str = "none"  # REQ-1467: none | required
    # REQ-1943: the Sensitive data option. Left out (None), a saved tag keeps what it has; a new
    # one is not sensitive.
    sensitive: bool | None = None
    # REQ-2208: each assignment must cite a library document or section (a gap, never refused).
    requires_citation: bool = False
    # REQ-2208 (THE TAGS REPORT): required on every object of the kinds applies_to lists; the tags
    # report lists each object without it, nothing is refused.
    required: bool = False
    # REQ-2208 (A TAG IS OFFERED BY DOMAIN): the domains whose objects the tag is offered on, none
    # meaning every domain. Left out (None), a saved tag keeps the list it has; a new one names none.
    allowed_domains: list[str] | None = None
    # REQ-1375: whether a column derived from one carrying the tag is given it: never | same_values
    # | any_use. Left out (None), a saved tag keeps what it has; a new one is never copied.
    copy_to_derived: str | None = None


@strawberry.input
class LibraryCitationInput:  # REQ-2208
    """A reference library document to cite, or a section of it: by its heading, or by its page
    when it has none; neither cites the whole document."""

    document_id: int
    section_heading: str | None = None
    section_page: int | None = None


@strawberry.input
class TagParamValueInput:  # REQ-1467
    """One permitted parameter value for a parameterized tag.

    ``tag_id`` is the base id ("entity"), never an assigned "entity:customer" — a value belongs
    to the tag, not to another value.
    """

    tag_id: str
    value: str
    description: str = ""


@strawberry.input
class TagAssignmentInput:  # REQ-1377
    tag_id: str
    object_type: str  # one of models.TAG_OBJECT_TYPES
    source_id: str | None = None
    table_id: int | None = None
    column_name: str | None = None
    relationship_id: str | None = None
    command_name: str | None = None
    reason: str | None = None
    expires_on: str | None = None  # ISO date
    # REQ-2094: purpose, bases (ids) and review_on given; reason is the field above. Left out,
    # the stored ones stand.
    why: JsonScalar | None = None
    # REQ-2145: the glossary term an object_type "term" assignment is on.
    term_id: int | None = None
    product_id: str | None = None  # REQ-1634: the data product a "product" assignment is on
    # REQ-2208: the library document a "document" assignment is on, or a "section" one is in,
    # and that section's heading, or its page when it has none.
    document_id: int | None = None
    section_heading: str | None = None
    section_page: int | None = None
    # REQ-2208: the row rule (its id), role or metric an object_type "rls_rule", "role" or
    # "metric" assignment is on.
    rls_rule_id: int | None = None
    role_id: str | None = None
    metric_name: str | None = None
    agent_name: str | None = None  # REQ-2465
    domain_id: str | None = None  # REQ-1375 (amended 2026-12-08): a "domain" assignment's
    # REQ-2145: on a column, put the tag on the column's term instead, so it covers every column
    # with the same meaning, those to come included.
    also_term: bool = False


@strawberry.input
class TagTargetInput:  # REQ-2208
    """An object a tag may be put on, named as a ``TagAssignmentInput`` names it, without a tag:
    the tags offered on it are asked of the server, which knows the object's domains."""

    object_type: str  # one of models.TAG_OBJECT_TYPES
    source_id: str | None = None
    table_id: int | None = None
    column_name: str | None = None
    relationship_id: str | None = None
    command_name: str | None = None
    term_id: int | None = None
    product_id: str | None = None
    document_id: int | None = None
    section_heading: str | None = None
    section_page: int | None = None
    rls_rule_id: int | None = None
    role_id: str | None = None
    metric_name: str | None = None
    agent_name: str | None = None  # REQ-2465
    domain_id: str | None = None  # REQ-1375 (amended 2026-12-08)


@strawberry.type
class TechnicalScopeType:  # REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS)
    """What the ontology leaves out by domain: every technical domain, those that carry technical
    built in and immutable, and the tables of a technical domain a person brought back by taking
    technical off them."""

    domains: list[str]
    built_in_domains: list[str]
    removed_table_ids: list[int]


#: The field metadata naming what a registration gives a setting it leaves out.
REGISTERS_AS = "registers_as"


def _kept_when_left_out(registers_as: Any = None, takes: Any = None) -> Any:
    """A setting of a table or column save that may be left out (REQ-1320): an update then keeps
    what the table has, and a registration gives it ``registers_as`` (a value, or a list's factory).
    Null clears a setting that can have none; ``takes`` is the nullable type of one that cannot,
    so that leaving it out can be told from a value, and null is refused by name.
    ``_left_out.py`` fills in both before anything reads the input."""
    given: dict[str, Any] = {"metadata": {REGISTERS_AS: registers_as}}
    if takes is not None:
        given["graphql_type"] = takes
    return strawberry.field(default=strawberry.UNSET, **given)


@strawberry.input
class ColumnInput:  # REQ-040, REQ-041, REQ-393, REQ-399
    name: str
    visible_to: list[str]
    masks: list[MaskEntryInput] = _kept_when_left_out(list, list[MaskEntryInput] | None)  # REQ-2059
    alias: str | None = _kept_when_left_out()
    description: str | None = _kept_when_left_out()
    # Canonical IR data-type (REQ-846) a steward assigned during schema discovery. Authoritative for
    # a manually-defined column (a non-SQL source the engine can't introspect); the landing write
    # face maps IR → the store's physical type. Null when the type is filled by introspection.
    data_type: str | None = _kept_when_left_out()
    # REQ-826 (A MEASURED SIZE CAN BE DECLARED): declares the size data_type gives as it stands,
    # though it was measured. Left out or false, a measured size stays measured: saving the
    # column unchanged does not declare it. A size other than the measured one declares itself.
    declare_size: bool = False
    # REQ-2171: the subtype of data_type the column registers as, when it has one.
    subtype: str | None = _kept_when_left_out()
    # REQ-1739: dot-notation JSON extraction path (e.g. "payload.order_id") for an `ingest` push
    # source's per-column mapping. Mirrors the core Column model's own `path` field
    # (provisa/core/models.py) and provisa/ingest/router.py's `_extract_row`, which already reads
    # it — this input type just never carried it, so the Sources UI had no way to set it.
    path: str | None = _kept_when_left_out()
    native_filter_type: str | None = _kept_when_left_out()
    # Whether the source requires a value for this parameter; None where it is not recorded.
    native_filter_required: bool | None = _kept_when_left_out()
    # REQ-1986: a steward made the parameter required for the table.
    required_by_steward: bool = _kept_when_left_out(False, bool | None)
    # REQ-421, REQ-2000: the column is an embedding of this registered model. The form carries
    # both, so an edit keeps or changes them.
    embedding: bool = _kept_when_left_out(False, bool | None)
    embedding_model: str | None = _kept_when_left_out()
    is_primary_key: bool = _kept_when_left_out(False, bool | None)
    is_foreign_key: bool = _kept_when_left_out(False, bool | None)
    is_alternate_key: bool = _kept_when_left_out(False, bool | None)
    scope: str = _kept_when_left_out("domain", str | None)
    # REQ-1908: the source stores this temporal column as an epoch number in this unit
    # ("s" | "ms" | "us"). Mirrors the core Column model's epoch_unit.
    epoch_unit: str | None = _kept_when_left_out()
    # REQ-1494: the column's kind of fake as declared, and whether it is stable.
    fake: str | None = _kept_when_left_out()
    fake_stable: bool = _kept_when_left_out(False, bool | None)
    # REQ-1494, REQ-1939: the column's synthetic rule, laid over its fake for generation only.
    synthetic_rule: str | None = _kept_when_left_out()
    # REQ-2094: the reason, purpose, bases and review-by date given for the fake and rule.
    fake_why: JsonScalar | None = None
    # REQ-1923 (amended 2026-12-12): on a table's first registration, the tags to apply of those
    # its source supplies for the column (AvailableColumnType.supplied_tags): [] applies none.
    # Null applies them all. An update changes no tag: assignTag and unassignTag do.
    supplied_tags: list[str] | None = None
    # REQ-2282 (amended 2026-12-12): the text tags the registration puts on the column,
    # natural_language or nl_timestamp, as textProposal suggests them. An update changes no tag.
    tags: list[str] | None = None


@strawberry.input
class UniqueConstraintInput:  # REQ-1093
    name: str
    columns: list[str]


@strawberry.input
class ComputedColumnInput:  # REQ-2378
    name: str
    expression: str


@strawberry.input
class LiveOutputConfigInput:  # REQ-565
    type: str  # "sse" | "kafka"
    topic: str | None = None
    key_column: str | None = None
    bootstrap_servers: str | None = None
    role: str | None = None  # REQ-286: the role a Kafka output publishes as


@strawberry.input
class LiveKafkaParamsInput:  # REQ-813
    topic: str
    format: str = "json"
    key_column: str | None = None
    landing_time_column: str | None = None  # REQ-813 (amended 2026-10-21)


@strawberry.input
class LiveDeliveryConfigInput:  # REQ-565, REQ-813
    strategy: str = "poll"  # poll | native | debezium | kafka
    watermark_column: str | None = None
    poll_interval: int = 10
    kafka: LiveKafkaParamsInput | None = None
    query_id: str | None = None
    outputs: list[LiveOutputConfigInput] = strawberry.field(default_factory=list)


@strawberry.input
class DeltaConfigInput:  # REQ-874
    """The table form's incremental-reload (delta) declaration. The cursor field is the table's
    ``watermark_column``; a delta is defined only for a SQL source (refused by name otherwise)."""

    query: str | None = None  # source-native delta query; None = generated for a SQL source
    apply: str = "upsert"  # upsert | append
    deletes: str = "none"  # none | tombstone
    tombstone_column: str | None = None
    rebuild_every: int | None = None  # seconds between whole rebuilds; None = never on a clock


@strawberry.input
class DeclinedTagInput:  # REQ-1375 (amended 2026-12-30)
    """A tag the save would copy to a derived column that its creator takes off it."""

    column: str
    tag_id: str


@strawberry.type
class CopiedTagType:  # REQ-1375 (amended 2026-12-30)
    """A tag a derived column is given of the columns it comes from."""

    column: str
    tag_id: str
    #: Those of its source columns the caller reads, each source.schema.table.column.
    sources: list[str]
    #: How many more there are.
    hidden: int
    #: Each of ``sources`` by its table's id (None: no table in service) and column, for a listing
    #: to leave out those its caller does not read.
    read_from: strawberry.Private[list[tuple[int | None, str]]] = strawberry.field(
        default_factory=list
    )


@strawberry.input
class TableInput:  # REQ-013, REQ-016, REQ-133, REQ-135, REQ-252
    source_id: str
    domain_id: str
    schema_name: str
    table_name: str
    columns: list[ColumnInput]
    # REQ-2307: the version the table was read at (RegisteredTable.version). updateTable is refused
    # without it, and refused when the table has changed since; a registration has none.
    version: int | None = None
    # REQ-1969: the confirmation a save with consequences was answered with
    # (schema.save_needs_confirmation, its params' ``confirmation``): it confirms exactly the list
    # that answer named.
    confirmed: str | None = None
    # REQ-318: the table's paging (the steward's, from what the source suggested); null declares
    # none. Left out, a registration declares none and an update keeps the stored paging.
    pagination: PagingInput | None = strawberry.UNSET
    alias: str | None = _kept_when_left_out()
    description: str | None = _kept_when_left_out()
    watermark_column: str | None = _kept_when_left_out()
    unique_constraints: list[UniqueConstraintInput] = _kept_when_left_out(
        list, list[UniqueConstraintInput] | None
    )  # REQ-1093
    # REQ-2378: the table's computed columns, checked against its columns when it is saved. Left
    # out, a registration declares none and an update keeps the stored ones; [] clears them.
    computed_columns: list[ComputedColumnInput] | None = strawberry.UNSET
    view_sql: str | None = _kept_when_left_out()
    # REQ-1921: the region the table's data lives in. Left out, a new table starts in its
    # source's region, else the connected one (a view: the connected one); null = no region.
    # On updateTable a region given moves the table (residency judged as setTableRegion judges
    # it); left out, the table stays where it is.
    region: str | None = strawberry.UNSET
    # REQ-1443: the data-quality contract (soda contract / GX suite) this table's rows are the scan
    # results of. The contract names what it scans, so the observed target is DERIVED from it
    # (REQ-939) and the results columns are replaced by the shipped schema at load.
    dq_contract: str | None = _kept_when_left_out()
    # REQ-1934: the Data Profiler source this table joins; None leaves (or keeps it out of) any.
    profiler_source_id: str | None = _kept_when_left_out()
    # REQ-1670: the Cypher that produces a neo4j table's rows; required under a neo4j source.
    query_template: str | None = _kept_when_left_out()
    # REQ-788: a files source table read as ONE logical table over the files this glob matches
    # under the source's path; source_file_column names an optional column carrying each row's
    # file path. None = a single-file table.
    file_glob: str | None = _kept_when_left_out()
    source_file_column: str | None = _kept_when_left_out()
    # REQ-1954: a ServiceNow table's import set: the staging table of the transform map its inserts
    # go through. None: its inserts are written to the table directly.
    import_set: str | None = _kept_when_left_out()
    # REQ-2061: the arguments its source takes, fixed by name for every read. Nullable, default
    # null: a JSON scalar's `{}` default cannot be printed as a GraphQL default value.
    arguments: JsonScalar | None = _kept_when_left_out()
    # REQ-2062: a SQL predicate over the table's own columns, applied when its replica lands.
    landing_filter: str | None = _kept_when_left_out()
    # REQ-2224: what a read does with nothing landed (None: the request timeout applies).
    read_wait: int | None = _kept_when_left_out()
    freshness_gate: bool | None = _kept_when_left_out()  # REQ-860: NULL = inherit source
    # REQ-1318: declarative metric-composed view definition; mutually exclusive with view_sql.
    # The server generates (and regenerates on metric change) the view SELECT from this spec.
    view_metrics: ViewMetricsInput | None = _kept_when_left_out()
    load_protected: bool | None = (
        _kept_when_left_out()
    )  # REQ-1141: NULL = inherit source load protection
    off_peak_window: str | None = (
        _kept_when_left_out()
    )  # REQ-1141: per-table "HH:MM-HH:MM" window override
    off_peak_tz: str | None = _kept_when_left_out()  # REQ-1141: per-table window zone override
    change_signal: str | None = (
        _kept_when_left_out()
    )  # REQ-929: override source change signal; None = inherit
    # REQ-1907: the table's own landing Cache TTL; null: none of its own (the source's applies).
    # Left out, a registration has none and an update keeps the stored one.
    cache_ttl: int | None = strawberry.UNSET
    # REQ-1865: replicated row by row, fetched by primary key as statements name the rows. Left
    # out, a registration is not and an update keeps what the table has.
    row_materialize: bool | None = strawberry.UNSET
    probe_query: str | None = _kept_when_left_out()  # REQ-929: source-native freshness probe
    probe_type: str | None = (
        _kept_when_left_out()
    )  # REQ-982: input-probe method; None = resolve per source class
    freshness_command: str | None = (
        _kept_when_left_out()
    )  # REQ-858: the command its freshness is asked of, under probe_type "command"
    materialize: bool = _kept_when_left_out(False, bool | None)
    mv_refresh_interval: int = _kept_when_left_out(300, int | None)
    mv_debounce_quiet: float = _kept_when_left_out(
        0.0, float | None
    )  # REQ-963: seconds of quiet before firing; 0 = real-time
    mv_debounce_max_delay: float = _kept_when_left_out(
        5.0, float | None
    )  # REQ-963: staleness cap under continuous churn
    push_debounce_quiet: float = _kept_when_left_out(
        0.0, float | None
    )  # REQ-1733: kafka/websocket CDC landing debounce
    push_debounce_max_delay: float = _kept_when_left_out(
        5.0, float | None
    )  # REQ-1733: staleness cap under continuous message churn
    mv_consistency: str = _kept_when_left_out(
        "shared", str | None
    )  # REQ-879: shared (fleet-coordinated) | distributed (per-instance)
    mv_preprocess: str | None = (
        _kept_when_left_out()
    )  # REQ-957: inline preprocess(rows, ctx) hook source
    mv_hold_on_failing_checks: bool = _kept_when_left_out(
        False, bool | None
    )  # REQ-2133: built-in preflight on failing checks
    # REQ-2109: the bitemporal declaration, all three or none.
    business_key: list[str] = _kept_when_left_out(list, list[str] | None)
    valid_time: str | None = _kept_when_left_out()
    recorded_time: str | None = _kept_when_left_out()
    mv_persist: str = _kept_when_left_out(
        "replace", str | None
    )  # REQ-965: replace | append | upsert
    mv_primary_key: list[str] = _kept_when_left_out(list, list[str] | None)  # REQ-970: row identity
    mv_incremental: bool = _kept_when_left_out(
        False, bool | None
    )  # REQ-969: incremental maintenance
    mv_rebuild_every: int | None = (
        _kept_when_left_out()
    )  # REQ-2249: whole rebuild interval of a view kept by @change
    mv_calendar: str | None = (
        _kept_when_left_out()
    )  # REQ-962: periodic-snapshot calendar (None = not periodic)
    mv_grain: str | None = (
        _kept_when_left_out()
    )  # REQ-962/1168: nesting grain ("daily".."annual") or "3WE"/"LFR"
    mv_allowed_lateness: float = _kept_when_left_out(
        0.0, float | None
    )  # REQ-961: seal-deadline slack (s)
    mv_expected_events: list[str] | None = (
        _kept_when_left_out()
    )  # REQ-961: preflight freshness contract
    mv_business_day_grain: bool = _kept_when_left_out(
        False, bool | None
    )  # REQ-962: gate windows to business days
    modeling_role: str | None = _kept_when_left_out()  # REQ-1320: "dimension" | "fact" | None
    modeling_history: str | None = _kept_when_left_out()  # REQ-1320: "scd2" | "snapshot" | None
    enable_aggregates: bool = _kept_when_left_out(
        True, bool | None
    )  # REQ-2400: on by default for a registered table
    enable_group_by: bool = _kept_when_left_out(False, bool | None)
    discover: bool = False  # REQ-252: infer columns from the live NoSQL source at registration
    live: LiveDeliveryConfigInput | None = _kept_when_left_out()  # REQ-565: live delivery config
    delta: DeltaConfigInput | None = (
        _kept_when_left_out()
    )  # REQ-874: incremental-reload declaration
    # REQ-2109 (settled): the settings that also have mutations of their own travel with the table,
    # so one registerTable / updateTable applies all of them in one control-plane transaction and a
    # refusal of any one leaves nothing saved. Left out (UNSET), a registration takes a new table's
    # value and an update keeps the stored one.
    gql_naming_convention: str | None = strawberry.UNSET
    role_ttl: list[RoleTtlInput] | None = strawberry.UNSET  # REQ-1907: the whole list
    root_fields: RootFieldsInput | None = strawberry.UNSET  # REQ-194, REQ-627: the whole set
    log: JsonScalar | None = strawberry.UNSET  # REQ-2451: {kind, describes, mapping}; null = none
    approval_hook: bool | None = strawberry.UNSET  # REQ-204: the approval hook is asked for it
    mdm_mapping: bool | None = strawberry.UNSET  # REQ-2281: entity builds read its crosswalk rows
    replicate: int | None = strawberry.UNSET  # REQ-826: null inherits the source's value
    write_grants: list[WriteGrantInput] | None = strawberry.UNSET  # REQ-2074: the whole set
    # REQ-1934, REQ-2109: row rules of this table (table_id is the table being saved), saved with
    # it: a profiler result table is registered with the rules its profiled table has.
    row_rules: list[RLSRuleInput] | None = strawberry.UNSET
    # REQ-1375 (amended 2026-12-30): the tags the save would copy to its derived columns
    # (copiedTags lists them) that it leaves off. They stay off.
    declined_tags: list[DeclinedTagInput] | None = None


@strawberry.type
class RelationshipParameterType:  # REQ-2099
    """A parameter of a relationship's target that the edge feeds, and the source column whose
    value it is given."""

    parameter: str
    source_column: str


@strawberry.input
class RelationshipParameterInput:  # REQ-2099
    parameter: str
    source_column: str


@strawberry.input
class RelationshipInput:  # REQ-019, REQ-020, REQ-158, REQ-413
    id: str
    # REQ-2114: a table is given by its registered name or its id.
    source_table_id: str
    target_table_id: str = ""  # empty for computed relationships
    source_column: str
    target_column: str = ""  # empty for computed relationships
    cardinality: str
    materialize: bool = False
    refresh_interval: int = 300
    target_function_name: str | None = None
    function_arg: str | None = None
    alias: str | None = None  # e.g. WORKS_FOR; unique per (source_table, alias)
    graphql_alias: str | None = None
    disable_cypher: bool = False  # when True, exclude from Cypher graph edges
    # REQ-2141: mark the rows this edge joins as the same entity (repositories/identity.py).
    same_entity: bool = False
    # REQ-2371: the kind a steward states, identity, lookup, hierarchical or related, which
    # confirms it. None states none: a stored relationship keeps its kind, a new one is given the
    # suggested kind (a name already in use gives its kind). Hierarchical on a one-to-one is
    # refused (schema.hierarchical_one_to_one).
    relation_kind: str | None = None
    # REQ-1586: junction declaration — the associative table this edge traverses, its two key
    # columns, an optional discriminator, and which source names the exposed Cypher type.
    via_table: str = ""  # registered table name of the junction; empty = FK/PK-backed edge
    via_source_column: str = ""
    via_target_column: str = ""
    via_type_column: str | None = None
    via_type_value: str | None = None
    via_label_source: str = ""
    # REQ-2099: the target's parameters this edge feeds, each from a source column.
    parameters: list[RelationshipParameterInput] = strawberry.field(default_factory=list)
    record_candidate: bool = False  # when True, also insert accepted relationship_candidates record
    # REQ-2219 (amended 2026-11-23): the Owner field names people (user ids); saving writes
    # their relationship_owner rows. None leaves them as they are.
    owners: list[str] | None = None
    # REQ-2219 (amended 2026-11-23): the roles the Owner field names. None leaves them as they are.
    owner_roles: list[str] | None = None
    # REQ-2145: a save that re-homes key refs off a tagged term takes the tags off those columns:
    # each lost tag confirmed, or carried to the term the column moves to.
    confirm_tag_loss: list[str] = strawberry.field(default_factory=list)
    carry_tags: bool = False


@strawberry.type
class JoinThroughType:  # REQ-1586
    """What joining two relationships through the table they share makes: one junction-backed
    relationship from ``source_table`` to ``target_table`` through ``via_table``, many-to-many,
    named ``name`` (told apart as generated names are, REQ-415). ``shape``: ``junction`` (the two
    refer from the middle table) or ``shared_dimension`` (the two refer to it). ``attributes``:
    the middle table's columns that are no key of the join."""

    shape: str
    name: str
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    via_table: str
    via_source_column: str
    via_target_column: str
    attributes: list[str]


@strawberry.input
class CodeResolverInput:  # REQ-2249
    """A code resolver set as the form saves it: the resolver relating ``source_table`` to
    ``target_table``, each table's key, the resolver's columns carrying them, and how often its
    landed matches are worked out again at the latest (provisa/api/admin/code_resolver.py)."""

    id: str
    resolver: str
    source_table: str
    source_column: str
    source_match: str
    target_table: str
    target_column: str
    target_match: str
    refresh_interval: int = 300
    #: Its landed matches kept by the resolver's @change function, rebuilt whole every
    #: ``rebuild_every`` seconds (required while on).
    incremental: bool = False
    rebuild_every: int | None = None


@strawberry.type
class IncrementalOptionType:  # REQ-2249
    """Whether a view's incremental setting may be on. When not, ``code`` and ``reason`` say why
    (the form disables the setting with that reason)."""

    available: bool
    code: str | None = None
    reason: str | None = None


@strawberry.type
class CodeResolverType:  # REQ-2249
    """A code resolver set in service, read back from its three objects."""

    id: str
    resolver: str
    source_table: str
    source_column: str
    source_match: str
    target_table: str
    target_column: str
    target_match: str
    refresh_interval: int
    incremental: bool = False
    rebuild_every: int | None = None

    @strawberry.field
    async def incremental_option(self) -> IncrementalOptionType:
        """Whether its landed matches may be kept incrementally: only when the resolver's source
        declares a @change function for the set's bridge (named by the set's id)."""
        from provisa.api.admin.code_resolver import incremental_option

        return await incremental_option(self.resolver, self.id)


@strawberry.input
class EntityInput:  # REQ-1164: dimension / hub+satellite sugar → lowers to a (bitemporal) MV
    name: str
    source: str  # source relation the projection reads from (e.g. "raw.customers")
    domain_id: str
    key: list[str]
    attributes: list[str] = strawberry.field(default_factory=list)
    history: str = "none"  # none | scd2 | snapshot
    # REQ-2109: a historized entity's valid-time and recorded-time columns.
    valid_time: str | None = None
    recorded_time: str | None = None
    visible_to: list[str] = strawberry.field(default_factory=lambda: ["public"])
    # REQ-2199: the registered table's description (a modeling wizard's first draft of it).
    description: str | None = None


@strawberry.input
class MeasureInput:  # REQ-1164
    column: str
    agg: str = "sum"  # sum | avg | min | max | count


@strawberry.input
class DimRefInput:  # REQ-1164
    entity: str  # referenced Entity name
    via: str  # FK column on the fact source


@strawberry.input
class FactInput:  # REQ-1164: star fact / DV link sugar → lowers to an aggregate MV + relationships
    name: str
    source: str
    domain_id: str
    grain: list[str]
    measures: list[MeasureInput] = strawberry.field(default_factory=list)
    dimensions: list[DimRefInput] = strawberry.field(default_factory=list)
    visible_to: list[str] = strawberry.field(default_factory=lambda: ["public"])
    # REQ-2199: the registered table's description (a modeling wizard's first draft of it).
    description: str | None = None


@strawberry.type
class ViewMetricsType:  # REQ-1318: declarative metric-composed view spec (persisted alongside view_sql)
    metrics: list[str]
    dimensions: list[str]
    filters: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class ViewGeneratorType:  # REQ-2281: what generates a view's SQL (_generated_view.Generator)
    kind: str  # entity, entities, library or metrics
    entity: str | None = None  # the entity an adopted golden record is made from


@strawberry.input
class ViewMetricsInput:  # REQ-1318: declarative metric-composed view definition
    metrics: list[str]
    dimensions: list[str]
    filters: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class DqCheckType:  # REQ-1443: one check as the contract panel renders and edits it
    """``definition`` is the check's own ARGS as authored (a soda check body, a GX expectation's
    kwargs), not a normalized summary — which is what lets the panel round-trip a pasted contract
    without dropping a threshold it has no editor for. The dialect's envelope is not in it: the
    serializer restates it, so the row shows only what an operator can change. ``extra`` carries the
    keys GX's own serializer writes beside ``type``/``kwargs`` (``id``, ``meta``, ``notes``) verbatim
    so a pasted suite keeps them; it is empty for soda."""

    column_name: str  # "" for a dataset-level check
    check_type: str
    definition: str
    extra: str = ""


@strawberry.input
class DqCheckInput:  # REQ-1443
    column_name: str
    check_type: str
    definition: str
    extra: str = ""


@strawberry.type
class DqCheckParamType:  # REQ-1443 clause 7: one editable field of a check's body
    """``value_type`` is what the editor renders (number | string | number_list | string_list |
    column | enum), and ``choices`` is non-empty only for ``enum``."""

    name: str
    value_type: str
    required: bool
    choices: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class DqCheckKindType:  # REQ-1443 clause 7: one check the picker may offer
    """The vocabulary is the CHECKER's, served from :mod:`provisa.dq.catalog` rather than held in
    the browser — a picker carrying its own copy of soda's or GX's check list is a second dialect
    that drifts from the one the worker runs. Empty ``comparators`` means the check takes no
    threshold; ``levels`` is ``["fail"]`` alone for GX, which has no warn level."""

    check_type: str
    scope: str  # column | dataset
    params: list[DqCheckParamType] = strawberry.field(default_factory=list)
    comparators: list[str] = strawberry.field(default_factory=list)
    metrics: list[str] = strawberry.field(default_factory=list)
    levels: list[str] = strawberry.field(default_factory=list)
    threshold_units: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class DqCheckColumnType:  # REQ-1443 clause 7
    """One column of the observed dataset and the checks offerable on ITS type."""

    name: str
    data_type: str | None
    checks: list[DqCheckKindType] = strawberry.field(default_factory=list)


@strawberry.type
class DqCheckCatalogType(
    ClientText
):  # REQ-1443 clause 7: the picker's offer, scoped to the real dataset
    """``columns`` is empty and ``error`` non-null when the contract's dataset resolves to no
    governed table — the same failure the registration reports, surfaced while the operator is still
    editing rather than at scan time."""

    dataset_checks: list[DqCheckKindType] = strawberry.field(default_factory=list)
    columns: list[DqCheckColumnType] = strawberry.field(default_factory=list)
    error: str | None = None


@strawberry.input
class DqCheckBuildInput:  # REQ-1443 clause 7
    """What the picker, threshold editor and severity control produce for ONE check.

    ``params`` is JSON text because a check's body is per-check-type (soda's valid_values, GX's
    regex) — modelling it as typed fields would put the checker's vocabulary in the schema, which is
    the thing :mod:`provisa.dq.catalog` exists to keep in one place."""

    check_type: str
    column_name: str = ""
    params: str = ""
    comparator: str = ""
    threshold_value: float | None = None
    metric: str = ""
    unit: str = ""
    level: str = "fail"


@strawberry.type
class DqCheckDefinitionType(ClientText):  # REQ-1443 clause 7
    """One built check's own text, or the reason it could not be built."""

    definition: str = ""
    error: str | None = None


@strawberry.type
class QueryPreviewColumnType:  # REQ-1670, REQ-1683
    name: str
    data_type: str
    # REQ-1980: where a pipeline's nested field is read from (dot notation); None for a top field.
    path: str | None = None


@strawberry.type
class QueryPreviewType(
    ClientText
):  # REQ-1670/REQ-1683: a query preview for Register Table on a query-API source
    """``error`` is non-null when the source is unreachable, the query fails, or a column returns
    a node/list instead of a scalar; the form keeps the operator's text and shows the message."""

    rows: list[JsonScalar] = strawberry.field(default_factory=list)
    columns: list[QueryPreviewColumnType] = strawberry.field(default_factory=list)
    error: str | None = None


@strawberry.type
class QdrantVectorType:  # REQ-1983: one vector of a Qdrant collection
    name: str  # "" for the collection's unnamed vector
    size: int
    distance: str  # Cosine, Dot, Euclid or Manhattan: what a search's score is
    # The registered models whose dimensions are the vector's size: what its column may name.
    models: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class DqContractType(ClientText):  # REQ-1443: the parsed contract behind the builder panel
    """``error`` is non-null when the raw text does not parse or names no dataset; the panel keeps
    the operator's text and shows the message rather than replacing it with an empty builder."""

    dataset: str | None = None
    checker: str = ""
    checks: list[DqCheckType] = strawberry.field(default_factory=list)
    error: str | None = None


@strawberry.type
class DqContractTextType(
    ClientText
):  # REQ-1443: edited rows serialized back into the contract's own dialect
    """The inverse of :class:`DqContractType`. Serialization is a server call so the dialect has one
    implementation; ``error`` carries a rejected build (an unparseable check body, a dataset that is
    not the three-part form) rather than emitting text the checker would refuse."""

    text: str = ""
    error: str | None = None


@strawberry.type
class DqDryRunType(ClientText):  # REQ-1443 clause 7: outcomes WITHOUT landing them
    """The failure mode this prevents is a contract that lands nothing but passing rows because its
    dataset name resolved somewhere else — so ``rows_tested`` and the per-check outcomes are shown as
    the checker reported them, not summarized to a verdict."""

    success: bool
    message: str = ""
    checker_version: str | None = None
    checks: list["DqDryRunCheckType"] = strawberry.field(default_factory=list)


@strawberry.type
class DqDryRunCheckType:  # REQ-1443
    column_name: str | None
    check_type: str
    outcome: str
    rows_tested: int | None = None
    failed_rows: int | None = None
    value: float | None = None
    diagnostics: str | None = None  # the per-check-type jsonb block, as JSON text


@strawberry.type
class MetricExpressionPartType:  # REQ-1317, REQ-2259
    """A run of a metric's expression text. ``table_id`` is the table it names, with ``column``
    the registered column when it names one; both null for text that names neither, or names one
    the caller is not answered."""

    text: str
    table_id: int | None = None
    column: str | None = None


@strawberry.type
class MetricDimensionType:  # REQ-1319, REQ-2259
    """A dimension of the metric by what it is a column of. ``path`` holds the foreign-key columns
    naming a role-playing dimension's path (``order_date``), and is empty for any other."""

    name: str
    table_id: int
    table: str
    column: str
    path: list[str] = strawberry.field(default_factory=list)


@strawberry.type
class MetricViewType:  # REQ-1318, REQ-2259: a view composed from the metric
    table_id: int
    name: str


@strawberry.type
class MetricType:  # REQ-1317: a governed, named aggregate definition (grain bound at query time)
    name: str
    expression: str
    datatype: str | None = None
    description: str | None = None
    ai_context: str | None = None  # REQ-1319: definition text for AI consumers
    # Null for a caller without view_governance (REQ-1134, REQ-1958).
    visible_to: list[str] | None = None
    from_fact: str | None = None  # REQ-1320: set when auto-registered from a fact measure
    term: str | None = None  # REQ-2243: the glossary term the metric names
    # REQ-1319: the dimensions it may be grouped by, as table.column, stated by the server once
    # (compiler/metric_dimensions.py) for every surface to read.
    dimensions: list[str] = strawberry.field(default_factory=list)
    # REQ-1319 (amended 2026-12-04): its domains, derived from the tables it reads and through the
    # metrics it references, theirs (domain_guard.derived_metric_domains); never declared.
    domains: list[str] = strawberry.field(default_factory=list)
    # REQ-2342: the people its Owner field names (metric_owner rows naming it, REQ-2219).
    owners: list[str] = strawberry.field(default_factory=list)
    # REQ-2319: listed in every domain, not only the domains it reads.
    public: bool = False
    # REQ-2259: what its panel links to (api/admin/_metric_links.py), narrowed to what the caller
    # is answered: the term's id and the fact's table id, null where it is not; the domains of
    # ``domains`` it is listed; the expression's text cut where it names a table or column; the
    # dimensions by table and column; the views composed from it.
    term_id: int | None = None
    fact_table_id: int | None = None
    listed_domains: list[str] = strawberry.field(default_factory=list)
    expression_parts: list[MetricExpressionPartType] = strawberry.field(default_factory=list)
    dimension_columns: list[MetricDimensionType] = strawberry.field(default_factory=list)
    dependent_views: list[MetricViewType] = strawberry.field(default_factory=list)


@strawberry.type
class DatasetMetricType:  # REQ-2243: a governed metric a dataset uses, as its readers see it
    name: str
    description: str | None = None
    ai_context: str | None = None  # REQ-1319
    # The glossary term the metric names, with its definition and calculation method.
    term: str | None = None
    term_definition: str | None = None
    term_calculation_method: str | None = None


@strawberry.input
class MetricInput:  # REQ-1317
    name: str
    expression: str  # must parse under sqlglot and contain ≥1 aggregate function
    datatype: str | None = None
    description: str | None = None
    ai_context: str | None = None  # REQ-1319
    # REQ-1317: None at create is the acting role and Viewer; the roles named otherwise.
    visible_to: list[str] | None = None
    term: str | None = None  # REQ-2243: the glossary term the metric names, by its name
    # REQ-2342: the people its Owner field names; None keeps the people it names.
    owners: list[str] | None = None
    # REQ-2319: listed in every domain. None keeps what it is; a new one is not public.
    public: bool | None = None


@strawberry.input
class LlmLimitInput:  # REQ-1174
    amount: float
    unit: str  # tokens | usd


@strawberry.input
class LlmWindowsInput:  # REQ-1174
    hour: LlmLimitInput | None = None
    day: LlmLimitInput | None = None
    week: LlmLimitInput | None = None
    month: LlmLimitInput | None = None


@strawberry.input
class RoleRateLimitInput:  # REQ-1174
    requests_per_second: int | None = None
    max_query_complexity: int | None = None
    max_query_time_ms: int | None = None
    llm_call_cap: LlmLimitInput | None = None
    llm_windows: LlmWindowsInput | None = None


@strawberry.input
class SessionVarInput:  # REQ-1682
    name: str
    value: str


@strawberry.input
class RoleInput:  # REQ-042
    id: str
    description: str  # REQ-2080: required; an empty one is refused
    capabilities: list[str]
    domain_access: list[str]
    rate_limit: RoleRateLimitInput | None = None  # REQ-1174
    parents: list[str] = strawberry.field(default_factory=list)  # REQ-2155: in declared order
    # REQ-1921: with data_residency, the region values its grant covers (regions, "no_region").
    residency_values: list[str] = strawberry.field(default_factory=list)
    # REQ-1682: the role's own constant session values; the whole set, as the form holds it.
    session_vars: list[SessionVarInput] = strawberry.field(default_factory=list)
    # REQ-2077: remove a grant of the role once unused this many days; null: never.
    inactivity_days: int | None = None
    # REQ-2219: what a holder gets with no list, {kind: [identifier, ...]}. Left out, a save that
    # changes domain_access writes it from them, and one that does not keeps what is stored.
    default_entitlements: JsonScalar | None = None


@strawberry.input
class WritePresetInput:  # REQ-2074
    column: str
    source: str  # session | literal | now
    name: str | None = None
    value: str | None = None


@strawberry.input
class WriteGrantInput:  # REQ-2074
    """One role's write grant on a table for one operation. ``rows`` / ``check`` null: the
    role's read row filter; ``TRUE``: every row."""

    role: str
    operation: str
    columns: list[str] = strawberry.field(default_factory=list)
    rows: str | None = None
    check: str | None = None
    presets: list[WritePresetInput] = strawberry.field(default_factory=list)
    # REQ-2094: reason, purpose, bases and review_on given; left out, the stored ones stand.
    why: JsonScalar | None = None


@strawberry.input
class RLSRuleInput:  # REQ-041, REQ-402
    table_id: str | None = None  # table name (resolved to ID); mutually exclusive with domain_id
    domain_id: str | None = None  # domain ID for domain-level rules
    action_name: str | None = None  # REQ-1679: a tracked function/webhook, by name
    tag_id: str | None = None  # REQ-1384: a user tag; the rule covers every table carrying it
    role_id: str = ""
    filter_expr: str = ""
    description: str = ""  # REQ-2081: required; an empty one is refused
    # REQ-2094: reason, bases and review_on given; left out, the stored ones stand.
    why: JsonScalar | None = None
    # REQ-2188: what the rule narrows: any of R read, U update, D delete.
    rights: list[str] = strawberry.field(default_factory=lambda: ["R"])
    id: int | None = None  # the rule this save edits; None: a new rule, or its rights' own
    # REQ-2188: a person adding a rule: it replaces no rule of the same rights, it is refused.
    creating: bool = False


@strawberry.type
class MVType:  # REQ-135, REQ-158, REQ-159, REQ-160
    id: str
    source_tables: list[str]
    target_table: str
    refresh_interval: int
    enabled: bool
    status: str
    last_refresh_at: float | None
    row_count: int | None
    last_error: str | None
    # REQ-2109: the table whose version log this view is (bitemporal_capture); None for any other.
    version_log_of: str | None = None
    allowed_lateness: float = 0.0  # REQ-961: how late a row its refresh reads may be committed


@strawberry.type
class CacheStatsType:
    total_keys: int
    hit_count: int
    miss_count: int
    store_type: str
    # Redis-only operational stats (None for the noop store, which exposes none of them).
    used_memory_bytes: int | None = None
    max_memory_bytes: int | None = None
    evicted_keys: int | None = None
    # REQ-2399: cache writes skipped because Redis was within its headroom of maxmemory.
    skipped_writes: int | None = None
    expired_keys: int | None = None
    connected_clients: int | None = None
    ops_per_sec: int | None = None


@strawberry.type
class CacheTableStatType:
    table_id: int
    cached_entries: int


@strawberry.type
class ClusterNodeType:  # REQ-1916
    """A node now in the cluster (the platform state store's node list)."""

    node_id: str
    host: str
    pid: int
    mode: str  # every | query | coordinator
    # REQ-1922: the platform region the node serves; null when the platform declares none (and
    # the admin then shows no region at all).
    region: str | None
    started_at: str
    last_seen: str


@strawberry.type
class HotTableStatType:
    table_name: str
    catalog: str
    schema_name: str
    row_count: int
    # What Provisa is keeping for this table, as one value rather than a tier/state pair:
    # "hot_candidate" (registered for promotion, nothing mirrored yet, so no row count),
    # "hot" (mirrored into the response store for JOIN inlining),
    # "replica" (past its Hot threshold and served from its replica, REQ-826),
    # "replica_building" (past its threshold, read live while its replica is built; no row
    # count yet). REQ-241 makes the tiers exclusive.
    kind: str
    # REQ-1922: the home region of the underlying table (null when none / no regions declared), so
    # the admin hot-tables list carries a region column and filters by region like the other lists.
    region: str | None = None


@strawberry.type
class ReplicaIndexType(ClientText):  # REQ-2015
    """One index a replica's standing landing asked for, and how it stands."""

    name: str
    columns: list[str]
    primary: bool  # the table's declared key, enforced as a key
    state: str  # built | pending | failed
    # A failed one: its English text, and the code the UI words (replica.index_duplicate_key,
    # replica.index_failed).
    error: str | None
    error_code: str | None


@strawberry.type
class ReplicaBuildType:  # REQ-1915
    """One replica and its build, as an operator sees it."""

    source_id: str
    schema_name: str
    table_name: str
    # REQ-1922: the home region of this replica's table (null when none / no regions declared), so
    # the replica-status list carries a region column and filters by region like the other lists.
    region: str | None = None
    # idle (built, nothing pending) | requested | building | failed | retired (the model no
    # longer declares it; it is dropped after a grace period)
    state: str
    requested_reason: str | None
    method: str | None  # engine_statement | stream_batches, of the running or last build
    load_kind: str | None  # bulk_stream | row_copy
    started_at: str | None  # ISO 8601, UTC
    # A float: a GraphQL Int is 32 bits, and a replica can hold more than 2^31 rows.
    rows_copied: float | None
    rows_per_second: float | None  # a running build's rate so far
    # A running build waiting out a throttle: {"by", "seconds", "until"}; None when not.
    wait: JsonScalar | None
    # The rows of the last build that copied the whole table; None before the first. An
    # estimate of the table's size for a running build's progress, never a promise.
    completed_rows: float | None
    # A running build that lands a part at a time: {"done", "total", "unit", "first"}.
    progress: JsonScalar | None
    # The replica is read while its first build is still filling it.
    partial: bool
    completed_at: str | None  # None: there is no replica yet
    verified_at: str | None  # REQ-855: its probe last found the source unchanged; None: not since
    next_refresh_at: str | None
    # The last failure: its English text, and (REQ-1350) the code and params the UI renders
    # in its own language when the cause is one Provisa names.
    last_error: str | None
    last_error_code: str | None
    last_error_params: JsonScalar | None
    # Builds that have failed in a row since the last one that completed. A failing build is
    # tried again after ``replication.retry_interval``, doubled for each failure in a row up
    # to ``replication.retry_interval_max``; ``next_attempt_at`` is when (ISO 8601, UTC).
    failed_attempts: int
    next_attempt_at: str | None
    # Why a requested build has not started: English text and its code.
    waiting_on: str | None
    waiting_on_code: str | None
    # REQ-1861: a table that follows its source's change feed, while the listener is down:
    # since when (ISO 8601, UTC) and the server's own reason. None while it is watching.
    feed_down_since: str | None
    feed_error: str | None
    # REQ-874: the last build of a delta table. ``delta_skipped`` names why it was a whole rebuild
    # instead of a delta (a ``delta.SKIP_*`` code), or None when a delta was applied; ``delta_cursor``
    # is the stored watermark the next delta resumes from. Both None for a non-delta table.
    delta_skipped: str | None
    delta_cursor: JsonScalar | None
    # What the last completed build had to say of the copy it made: a list of {code, params},
    # each a code the UI words in its own language (``replication.unreadable_messages``) and
    # its particulars. Empty: nothing.
    build_notes: JsonScalar
    # REQ-2015: each index the standing landing asked for, and how it stands.
    indexes: list[ReplicaIndexType]


@strawberry.type
class ReplicaBuildsType:  # REQ-1915
    builds: list[ReplicaBuildType]
    # The last failure of the step that brings replicas in line with the model, for the acting
    # org; None when the last pass succeeded.
    convergence_error: str | None
    convergence_error_at: str | None


@strawberry.type
class MaterializeStoreInfoType:
    engine_name: str
    # None when the engine has no materialization store configured yet — the panel still shows the
    # engine + MV count; the UI renders storeRef only when present.
    store_ref: str | None
    mv_count: int
    # True when the resolved materialization store is INSTANCE-LOCAL (a local file store, e.g. the
    # embedded DuckDB/SQLite default) rather than a shared store. Behind a load balancer / multiple
    # instances, a local store means each instance keeps its own copy (eventual divergence). Derived
    # from the resolved store DSN, so it reflects the Settings override too, not just the engine.
    instance_local_store: bool


@strawberry.type
class ProtocolHealthType:
    """Liveness of a separate socket listener (gRPC, Arrow Flight, pgwire, bolt), or of a query
    surface on the HTTP listener (SPARQL, GraphQL, Cypher, REST, JSON:API).

    ``status`` is one of "running" | "down" | "disabled". "disabled" means the protocol was
    never started (no bound port) or its routes are not mounted; "down"/"running" come from a
    TCP-connect liveness probe, or for an HTTP surface from its routes being mounted. A listener
    has a ``port``, an HTTP surface a ``path``.
    """

    name: str
    status: str
    port: int | None
    path: str | None = None


@strawberry.type
class SystemHealthType:
    engine_connected: bool
    engine_worker_count: int
    engine_active_workers: int
    metadata_pool_size: int  # tenant metadata-DB pool; -1 = pool doesn't track size
    metadata_pool_free: int
    metadata_dialect: str  # sqlalchemy dialect of the metadata DB (postgresql, sqlite, …)
    cache_mode: str  # "disabled" | "embedded" | "server"
    cache_connected: bool
    protocols: list[ProtocolHealthType]
    mv_refresh_loop_running: bool


@strawberry.type
class ScheduledTaskType:  # REQ-533, REQ-2054
    """A trigger: when it fires, what it runs, as which role, and how its last run ended."""

    id: str
    name: str
    # REQ-2054: what fires it -- "schedule" (``cron_expression``), "change" or "event" (on
    # ``on_table``, for ``on_event``: change | error | quarantine).
    fires_on: str
    cron_expression: str | None
    every_minutes: int | None  # the text scan's schedule, in place of a cron expression
    on_table: str | None
    on_event: str | None
    webhook_url: str | None
    # REQ-1003, REQ-2054, REQ-2471: "webhook" | "sql" | "command" | "agent"; or "text_scan", the
    # scan of text for entities (REQ-2282), which the Entities settings own and no trigger edit does.
    kind: str
    sql: str | None  # REQ-1003: SQL statement for a SQL trigger
    command: str | None  # REQ-2054: the command a command trigger runs
    agent: str | None  # REQ-2471: the agent an agent trigger starts
    person: str | None  # and who it acts for, under the approval they gave it
    role: str | None  # the role a SQL or command trigger runs as
    enabled: bool
    # Its last run (REQ-2054): when, how it ended (succeeded | refused | failed), why when it
    # did not succeed, and what fired it ("change:<table>"; None for a schedule).
    last_run_at: str | None
    last_outcome: str | None
    last_error: str | None
    last_fired_by: str | None
    next_run_at: str | None  # a schedule's next firing; None for one on a table


@strawberry.type
class TriggerLoadTotalType:  # REQ-2054 (TRIGGER LOAD)
    """One trigger's, or one owner's, runs over the load view's window: how many ran, were skipped
    or did not succeed, and their total time, CPU, engine time and rows, and the longest wait."""

    trigger_id: str | None  # the trigger, in the top triggers; None in the top owners
    owner_kind: str  # hand | mv | bot (the trigger's owner, in the top triggers)
    owner_id: str | None  # the owning MV's or bot's id; None for a trigger made by hand
    runs: int
    skipped: int
    failed: int
    total_ms: float
    cpu_ms: float
    engine_ms: float
    rows: int
    max_wait_ms: float


@strawberry.type
class TriggerLoadRunType(ClientText):  # REQ-2054 (TRIGGER LOAD)
    """One trigger run, or one skipped firing, as the load view lists it."""

    trigger_id: str
    owner_kind: str
    owner_id: str | None
    fired_by: str | None
    due_at: str
    started_at: str
    wait_ms: float
    duration_ms: float
    cpu_ms: float
    rows: int | None
    engine_ms: float | None
    outcome: str  # succeeded | refused | failed | skipped
    error: str | None


@strawberry.type
class TriggerLoadType:  # REQ-2054 (TRIGGER LOAD)
    """The load of the org's triggers since ``since``: top triggers and top owners by total time
    or CPU, and the runs that overlapped another run of their trigger, were skipped, or waited."""

    since: str
    window_hours: int
    rank_by: str  # time | cpu
    top_triggers: list[TriggerLoadTotalType]
    top_owners: list[TriggerLoadTotalType]
    overlapped: list[TriggerLoadRunType]
    skipped: list[TriggerLoadRunType]
    waited: list[TriggerLoadRunType]


@strawberry.type
class TextEmbeddingType(ClientText):  # REQ-2282
    """The embedding of one ``natural_language`` column: how far it has got, and how its last
    refresh ended."""

    table_id: int
    domain_id: str
    table_name: str
    column_name: str
    # no_key (its table declares no key, so it cannot be embedded) | waiting (never run) |
    # requested | running | paused | failed | finished
    state: str
    # Its texts, as its last refresh counted them: those embedded and those the service refused.
    # None before its first.
    texts: int | None
    embedded: int | None
    refused: int | None
    per_second: float | None  # texts embedded a second by the refresh under way, or by the last
    seconds_left: int | None  # of a refresh under way, at that rate
    # When its last refresh finished, and how many rows it added, changed and removed.
    finished_at: str | None
    added: int | None
    changed: int | None
    removed: int | None
    model: str | None
    service: str | None  # the model's provider
    service_host: str | None  # its address, where it is the org's own; told to who manages it
    error: str | None  # why its last refresh stopped short
    can_manage: bool  # the caller may run, pause and resume it


@strawberry.enum
class GrantKind(enum.Enum):  # REQ-1918
    """An object whose grant list names roles: a role is taken off it one object at a time."""

    METRIC = "metric"
    COMMAND = "command"
    WEBHOOK = "webhook"


@strawberry.type
class RegionChoicesType:  # REQ-1921
    """The regions an object of the org may name, and the one the operator is connected to;
    both empty/null when the platform declares no regions (the admin then shows none)."""

    regions: list[str]
    connected: str | None


@strawberry.type
class MutationResult(ClientText):  # REQ-533
    success: bool
    message: str
    # Hybrid server i18n (REQ-1350): stable code + params let the UI render
    # a localized message; English `message` remains the fallback.
    code: str | None = None
    params: JsonScalar | None = None
    # REQ-2282: the table a registration registered; None for any other mutation.
    registered: strawberry.Private[Any] = None  # a TableInput

    @strawberry.field
    async def text_proposal(self) -> TextProposalType | None:  # REQ-2282
        """What the sample of the table this registered proposes for its text, read when it is
        asked for; null for a mutation that registered none. The table is tagged only as its
        registration stated."""
        if self.registered is None:
            return None
        from provisa.api.admin._text_proposal import registered_proposal

        return await registered_proposal(self.registered)


@strawberry.type
class TableAccessType:  # REQ-2234
    """The ways to reach a registered table, each ready to copy. ``pgwire`` and ``rest`` are None
    where that listener or surface is not serving."""

    graphql: str
    sql: str
    pgwire: str | None
    rest: str | None
    mcp: str


@strawberry.type
class TableRegistrationOutcome:  # REQ-2234
    """One table of several registered in one action: what its own registration answered."""

    table_name: str
    result: MutationResult


@strawberry.type
class RelationshipOutcome:  # REQ-1914
    """One relationship of several created in one action: what its own creation answered."""

    id: str
    result: MutationResult


@strawberry.type
class BulkDeleteRefusal:  # REQ-2240
    """One row of a bulk delete its single delete refused: its name, why, and what still refers
    to it (none where the refusal was not over dependents)."""

    name: str
    reason: str
    dependents: list[JsonScalar]


@strawberry.type
class BulkDeleteResult:  # REQ-2240
    """A bulk delete's answer: the names of the rows deleted, and each row refused."""

    deleted: list[str]
    refused: list[BulkDeleteRefusal]


# --- Compile / Submit types ---


@strawberry.type
class ColumnAliasType:
    field_name: str
    column: str


@strawberry.type
class EnforcementType:  # REQ-038, REQ-040, REQ-041, REQ-263
    rls_filters_applied: list[str]
    columns_excluded: list[str]
    schema_scope: str
    masking_applied: list[str]
    ceiling_applied: str | None
    route: str


@strawberry.type
class CompileQueryResult:  # REQ-262, REQ-263, REQ-267
    sql: str
    semantic_sql: str
    engine_sql: str | None
    direct_sql: str | None
    route: str
    route_reason: str
    sources: list[str]
    root_field: str
    canonical_field: str
    column_aliases: list[ColumnAliasType]
    enforcement: EnforcementType
    optimizations: list[str]
    warnings: list[str]
    compiled_cypher: str | None
    cypher_error: str | None
    compiled_sparql: str | None
    sparql_error: str | None
    # REQ-062, REQ-2136: the same read on "grpc", "jsonapi", "rest" and "odata", each as POST
    # /data/sql/convert answers it: {query, clause, reason}, and JSON:API's first_page.
    apis: JsonScalar


@strawberry.input
class CompileQueryInput:
    query: str
    role: str
    variables: JsonScalar | None = None
    flat_sql: bool = False
    flat_cypher: bool = False
    node_only_cypher: bool = False
