# Copyright (c) 2026 Kenneth Stott
# Canary: 7a2c9e14-5b3d-4f80-9c6a-1e8d4b7f2a35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Branded sources carried by the remote GraphQL source (REQ-1923).

A brand is a named system whose API is GraphQL -- GitHub is the first. It adds to the generic
remote GraphQL source only what is particular to that system: where its endpoint is, how a
credential is presented and checked, its schema (public and the same for every customer, so it
ships with Provisa rather than being introspected at registration), and which of its errors mean
"this credential may not read that field". Everything else -- mapping the schema to tables,
reading them, governing them -- is the generic source's.

Adding a branded source registers no tables. Every table the schema offers is available, and
the steward registers the ones wanted, as for any source.
"""

# Requirements: REQ-1923, REQ-1875, REQ-2282
from __future__ import annotations

import gzip
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from provisa.compiler.naming import apply_sql_name
from provisa.graphql_remote.executor import NO_POLICY, ErrorPolicy
from provisa.graphql_remote.mapper import map_schema

_SCHEMA_DIR = Path(__file__).parent / "_known_schemas"

# Where a source row records its brand and namespace (``sources.federation_hints``).
BRAND_HINT = "brand"
NAMESPACE_HINT = "namespace"
# The values a brand's setup was given (Brand.setup) are the row's own ``brand_setup``
# (Source.brand_setup), not a hint: ``federation_hints`` maps names to strings.


@dataclass(frozen=True)
class SetupField:
    """A value a brand's setup asks for besides the credential, filling ``{name}`` in its URL
    (Shopify: the store, and the API version)."""

    name: str
    pattern: str  # what the value must match, whole
    default: str | None = None  # None: the steward must give it


class SetupInvalid(ValueError):
    """A brand's setup was given a value its field does not take, or none for a field that has
    no default. ``field``: which."""

    def __init__(self, brand: str, field: str, message: str):
        super().__init__(f"{brand}: {message}")
        self.field = field


def check_setup(
    label: str, fields: tuple[SetupField, ...], given: dict[str, str] | None
) -> dict[str, str]:
    """The setup values a brand's source is added with: each field's value as given, or its
    default. Raises :class:`SetupInvalid` naming the field for a missing or malformed value, and
    for a value given to a field the brand does not ask for. Shared by the GraphQL and OpenAPI
    brands (provisa.openapi.brands)."""
    given = {k: v.strip() for k, v in (given or {}).items()}
    known = {f.name for f in fields}
    unknown = sorted(set(given) - known)
    if unknown:
        raise SetupInvalid(label, unknown[0], f"setup takes no {unknown[0]!r}")
    values = {}
    for asked in fields:
        value = given.get(asked.name) or asked.default
        if not value:
            raise SetupInvalid(label, asked.name, f"setup needs {asked.name!r}")
        if not re.fullmatch(asked.pattern, value):
            raise SetupInvalid(
                label, asked.name, f"{asked.name} {value!r} is not of the form {asked.pattern}"
            )
        values[asked.name] = value
    return values


@dataclass(frozen=True)
class Brand:
    id: str  # the value the source picker sends and the source row records
    label: str  # what the user sees
    # The endpoint. A brand reached at a per-customer address writes it as a template whose
    # ``{name}`` parts are filled from its setup fields.
    url: str
    namespace: str  # default prefix of the source's table names
    verify_query: str  # a minimal query that succeeds only with a working credential
    # Error types the system returns, before running a query, for a field outside the
    # credential's grant. Such a field is left out of a table when it is registered
    # (provisa.graphql_remote.probe).
    refused_error_types: frozenset[str]
    # What the system's errors mean for a read (provisa.graphql_remote.executor.ErrorPolicy).
    error_policy: ErrorPolicy
    # How deep a nested object column is selected. A branded schema is large and densely
    # cross-referenced; the deployment-wide graphql_remote.max_object_depth is sized for a
    # customer's own schema and selects more than these systems will serve in one query.
    max_object_depth: int
    # How the system's message starts when it rejects a query as costing too much or being too
    # large. A system that prices a query and caps the price cannot serve a wide table whole:
    # a table whose query is so rejected at registration is refused with the system's message,
    # and the steward registers it with fewer columns. What a column costs depends on its kind
    # and on the page size, so the system's own answer is the measure, not a count of columns.
    too_complex_messages: tuple[str, ...] = ()

    # How far lists nested in an object column are followed, and how many of their items asked for.
    max_list_depth: int = 2
    max_list_items: int = 100
    field_overrides: dict[str, str] | None = None  # a brand's schema is mapped as shipped
    # What setup asks for besides the credential, for a brand whose ``url`` is a template.
    setup_fields: tuple[SetupField, ...] = ()
    # The header the credential is sent in, bare; None sends it as a bearer token.
    auth_header: str | None = None
    # Where scripts/bake_graphql_brand_schema.py introspects the shipped schema, for a brand
    # whose ``url`` is a template; empty for one whose ``url`` is the endpoint itself.
    schema_url: str = ""
    # REQ-2282: the fields that are prose, as the schema spells them, by the GraphQL type of a
    # table's rows; "*" names those of every type that has them. Registering a table tags their
    # columns natural_language. A text the system also serves as HTML or as Markdown is named by
    # its plain form alone. Empty for a system with no prose, which says so in
    # provisa.sources.applications.
    prose: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def auth(self, token: str) -> dict:
        if self.auth_header is not None:
            return {"type": "header", "header": self.auth_header, "token": token}
        return {"type": "bearer", "token": token}

    def setup(self, given: dict[str, str] | None) -> dict[str, str]:
        """The setup values a source is added with (:func:`check_setup`)."""
        return check_setup(self.label, self.setup_fields, given)

    def endpoint(self, setup: dict[str, str]) -> str:
        """The endpoint of a source added with ``setup`` (as :meth:`setup` returns it)."""
        return self.url.format(**setup)

    @property
    def introspection_url(self) -> str:
        """Where the shipped schema is read from when it is baked."""
        if self.setup_fields and not self.schema_url:
            raise ValueError(f"{self.label} is reached per customer and names no schema_url")
        return self.schema_url or self.url

    def schema(self) -> dict:
        return brand_schema(self.id)

    def table_index(self, namespace: str) -> dict[str, dict]:
        return _table_index(self.id, namespace)

    def row_type(self, namespace: str, table_name: str) -> str | None:
        """The GraphQL type of the rows of ``table_name`` (its registered name, or the remote
        field's as the remote spells it); None for a table the schema does not offer."""
        index = self.table_index(namespace)
        offered = index.get(table_name) or index.get(apply_sql_name(table_name))
        return None if offered is None else offered["gql_type_name"]


@dataclass(frozen=True, eq=False)
class LiveSchema:
    """What a plain remote GraphQL source offers: the schema its endpoint answered with, mapped
    under the deployment's traversal settings. It declares none of what a brand declares about
    its remote's errors, so a table of such a source is registered as mapped."""

    label: str
    introspected: dict
    max_object_depth: int
    max_list_depth: int
    max_list_items: int
    refused_error_types: frozenset[str] = frozenset()
    too_complex_messages: tuple[str, ...] = ()
    error_policy: ErrorPolicy = NO_POLICY
    # REQ-597: fields the steward reclassified between query and mutation.
    field_overrides: dict[str, str] | None = None

    def schema(self) -> dict:
        return self.introspected

    def table_index(self, namespace: str) -> dict[str, dict]:
        tables, _, _ = map_schema(
            self.introspected, namespace, "", "", field_overrides=self.field_overrides, only=set()
        )
        return {t["sql_name"]: t for t in tables}


# What a remote GraphQL source's tables are offered from: a brand's shipped schema, or a plain
# source's own.
SchemaOffer = Brand | LiveSchema


# The newest stable Admin API version when the shipped Shopify schema was baked
# (publicApiVersions); the version a Shopify source is added with unless the steward names one.
SHOPIFY_API_VERSION = "2026-10"


BRANDS: dict[str, Brand] = {
    "github": Brand(
        id="github",
        label="GitHub",
        url="https://api.github.com/graphql",
        namespace="gh",
        verify_query="query { viewer { login } }",
        refused_error_types=frozenset({"INSUFFICIENT_SCOPES"}),
        error_policy=ErrorPolicy(
            # FORBIDDEN: the token may not see this field on this row (a repository's
            # collaborators need push access to that repository). NOT_ORG_OWNED_REPO: the field
            # exists only for repositories an organization owns.
            row_field=frozenset({"FORBIDDEN", "NOT_ORG_OWNED_REPO"}),
            # A page whose rows together cost more than GitHub computes in one query.
            overload=frozenset({"RESOURCE_LIMITS_EXCEEDED"}),
            # GitHub's answer when a query runs past its ten-second limit carries no type.
            overload_messages=("Something went wrong while executing your query",),
        ),
        max_object_depth=0,
        prose={
            "*": ("description", "bodyText"),
            "CodeOfConduct": ("body",),
            "Discussion": ("title",),
            "Enterprise": ("readme",),
            "Issue": ("title",),
            "License": ("body",),
            "MarketplaceListing": ("shortDescription", "fullDescription", "extendedDescription"),
            "ProjectV2": ("shortDescription", "readme"),
            "PullRequest": ("title",),
            "RepositoryVulnerabilityAlert": ("dismissComment",),
            "SavedReply": ("body",),
            "SecurityAdvisory": ("summary",),
            "SponsorshipNewsletter": ("subject", "body"),
            "User": ("bio",),
            "UserStatus": ("message",),
        },
    ),
    "gitlab": Brand(
        id="gitlab",
        label="GitLab",
        url="https://gitlab.com/api/graphql",
        namespace="gl",
        # GitLab also serves anonymous callers and answers this with null, not an error, for a
        # token it does not recognize; the registration treats a null answer as a refusal.
        verify_query="query { currentUser { username } }",
        # GitLab answers a field the token may not see with null and no error.
        refused_error_types=frozenset(),
        error_policy=ErrorPolicy(),
        max_object_depth=0,
        # GitLab prices every query (200 points for an anonymous caller, 250 with a token) and
        # refuses one over 10,000 characters.
        too_complex_messages=("Query has complexity of", "Query too large"),
        # A commit's message is its title and its description, each a field of its own.
        prose={
            "*": ("description", "bio"),
            "AiMessage": ("content",),
            "AiSuggestedReviewer": ("reason",),
            "AlertManagementAlert": ("title",),
            "CiCatalogResourceVersion": ("readme",),
            "CiRunner": ("maintenanceNote",),
            "Commit": ("title",),
            "DuoWorkflow": ("summary",),
            "Epic": ("title",),
            "GroupSavedReply": ("content",),
            "Issue": ("title",),
            "MergeRequest": ("title",),
            "Note": ("body",),
            "PackageMetadataAdvisory": ("title",),
            "ProjectSavedReply": ("content",),
            "Requirement": ("title",),
            "SavedReply": ("content",),
            "Timelog": ("summary",),
            "Todo": ("body",),
            "UserAchievement": ("awardMessage",),
            "Vulnerability": ("title", "stateComment"),
            "VulnerabilityStateTransitionType": ("comment",),
            "WikiPage": ("content",),
            "WorkItem": ("title",),
            "WorkItemDescriptionTemplate": ("content",),
        },
    ),
    "shopify": Brand(
        id="shopify",
        label="Shopify",
        # Each store is its own endpoint, and the API version is part of the address.
        url="https://{store}.myshopify.com/admin/api/{api_version}/graphql.json",
        setup_fields=(
            # The store's handle, the part of its admin address before .myshopify.com.
            SetupField("store", r"[a-z0-9][a-z0-9-]*"),
            SetupField("api_version", r"\d{4}-\d{2}", default=SHOPIFY_API_VERSION),
        ),
        # Shopify's public copy of the Admin API, which answers introspection without a store
        # (the endpoint Shopify's own GraphQL codegen reads the schema from).
        schema_url=f"https://shopify.dev/admin-graphql-direct-proxy/{SHOPIFY_API_VERSION}",
        namespace="shopify",
        auth_header="X-Shopify-Access-Token",
        verify_query="query { shop { name } }",
        # A field outside the app's access scopes: "Access denied for orders field. Required
        # access: `read_orders` access scope."
        refused_error_types=frozenset({"ACCESS_DENIED"}),
        error_policy=ErrorPolicy(
            overload=frozenset({"MAX_COST_EXCEEDED"}),
            # The store's bucket of query points has too little left; extensions.cost says
            # what the query costs and how many points a second it restores.
            throttled=frozenset({"THROTTLED"}),
        ),
        max_object_depth=0,
        # Shopify prices every query and refuses one priced over 1,000 points: "Query cost is
        # 1850, which exceeds the single query max cost limit (1000)."
        too_complex_messages=("Query cost is",),
        # An article's and a page's body are served as HTML alone; a page's bodySummary is the
        # start of it.
        prose={
            "*": ("description", "note"),
            "Article": ("summary", "body"),
            "CashTrackingSession": ("openingNote", "closingNote"),
            "Comment": ("body",),
            "DraftOrder": ("note2",),
            "Event": ("message",),
            "FulfillmentEvent": ("message",),
            "FulfillmentOrderMerchantRequest": ("message",),
            "Page": ("body",),
            "PointOfSaleDevicePaymentSession": ("openingNote", "closingNote"),
            "ReturnLineItemType": ("customerNote", "returnReasonNote"),
            "ShopifyPaymentsDisputeEvidence": (
                "cancellationPolicyDisclosure",
                "cancellationRebuttal",
                "productDescription",
                "refundPolicyDisclosure",
                "refundRefusalExplanation",
                "uncategorizedText",
            ),
        },
    ),
}


def brand_of(federation_hints: dict | None) -> Brand | None:
    """The brand a source row records, or None for a plain remote GraphQL source. A row naming
    a brand this build does not carry is an error, not a plain source."""
    brand_id = (federation_hints or {}).get(BRAND_HINT)
    if not brand_id:
        return None
    if brand_id not in BRANDS:
        raise ValueError(f"source records brand {brand_id!r}, which this build does not carry")
    return BRANDS[brand_id]


@lru_cache(maxsize=None)
def brand_schema(brand_id: str) -> dict:
    """The brand's introspected schema, as shipped (scripts/bake_graphql_brand_schema.py)."""
    path = _SCHEMA_DIR / f"{brand_id}.json.gz"
    if not path.exists():
        raise FileNotFoundError(f"schema for brand {brand_id!r} is not shipped: {path}")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)["schema"]


@lru_cache(maxsize=None)
def _table_index(brand_id: str, namespace: str) -> dict[str, dict]:
    """Every table the brand's schema offers, by sql name, without columns."""
    tables, _, _ = map_schema(brand_schema(brand_id), namespace, "", "", only=set())
    return {t["sql_name"]: t for t in tables}


def available_tables(offer: SchemaOffer, namespace: str) -> list[dict]:
    """Every table the source offers under ``namespace``: how it is read, without its columns."""
    return list(offer.table_index(namespace).values())


def table_spec(offer: SchemaOffer, namespace: str, sql_name: str) -> dict | None:
    """How one of the source's tables is read (root field, row path, required arguments, page
    arguments), without its columns. None when the schema offers no such table."""
    return offer.table_index(namespace).get(sql_name)


def map_table(
    offer: SchemaOffer, namespace: str, source_id: str, domain_id: str, sql_name: str
) -> dict:
    """One of the source's tables in full, columns included."""
    return map_tables(offer, namespace, source_id, domain_id, [sql_name])[sql_name]


def map_tables(
    offer: SchemaOffer, namespace: str, source_id: str, domain_id: str, sql_names
) -> dict[str, dict]:
    """Several of the source's tables in full, columns included, by sql name: one walk of the
    schema for all of them, which costs what the walk for one does (REQ-464)."""
    index = offer.table_index(namespace)
    specs = {}
    for sql_name in sql_names:
        spec = index.get(sql_name)
        if spec is None:
            raise KeyError(f"{offer.label} offers no table {sql_name!r}")
        specs[sql_name] = spec
    tables, _, _ = map_schema(
        offer.schema(),
        namespace,
        source_id,
        domain_id,
        max_object_depth=offer.max_object_depth,
        max_list_depth=offer.max_list_depth,
        max_list_items=offer.max_list_items,
        field_overrides=offer.field_overrides,
        only={spec["name"] for spec in specs.values()},
    )
    by_name: dict[str, dict] = {}
    for t in tables:
        by_name.setdefault(t["name"], t)
    return {sql_name: by_name[spec["name"]] for sql_name, spec in specs.items()}


def offered_mutation_count(schema: dict) -> int:
    """How many commands a GraphQL schema offers: the fields of its mutation root."""
    root = (schema.get("mutationType") or {}).get("name")
    if root is None:
        return 0
    for t in schema.get("types") or []:
        if t.get("name") == root:
            return len(t.get("fields") or [])
    return 0
