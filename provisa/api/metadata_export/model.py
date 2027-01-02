# Copyright (c) 2026 Kenneth Stott
# Canary: efd43be2-01dc-4903-9259-48246805d571
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Vendor-neutral metadata model published to external catalogs (REQ-1070).

Every adapter maps FROM this model. None of them reads ``ProvisaConfig`` directly — that
indirection is what lets OpenLineage, OpenMetadata, Atlas, DataHub, Atlan and Collibra
share one definition of what Provisa knows (REQ-1069).
"""

# Requirements: REQ-1069, REQ-1070, REQ-1071, REQ-1953

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

from provisa.core.models import OfferContract


class AssetKind(str, Enum):  # REQ-1070
    """The asset granularities Provisa publishes."""

    SOURCE = "source"
    TABLE = "table"
    COLUMN = "column"
    DOMAIN = "domain"
    DATA_PRODUCT = "data_product"  # REQ-1634


@dataclass(frozen=True)
class AssetRef:  # REQ-1070
    """A catalog-independent address for one published asset.

    ``parts`` is the hierarchy from the outermost container inward — ``(source, table)`` for
    a table, ``(source, table, column)`` for a column. Adapters render it into whatever
    their catalog calls a fully-qualified name.
    """

    kind: AssetKind
    parts: tuple[str, ...]

    def fqn(self, separator: str = ".") -> str:
        return separator.join(self.parts)


@dataclass
class OwnerRef:  # REQ-609, REQ-1070
    """Accountable party for an asset — a domain steward or a relationship's owner."""

    id: str
    kind: str  # "steward" | "relationship_owner"


@dataclass
class DomainAsset:  # REQ-609, REQ-1070
    """A governed domain.

    ``steward`` is None only for a domain that has not been assigned one. REQ-609 forbids
    such a domain from serving governed data, so it publishes as ``pending`` rather than
    being dropped — the catalog should show the gap, not hide it.
    """

    id: str
    description: str
    steward: OwnerRef | None
    pending: bool
    # REQ-1385: stable business-identity address (provisa:// scheme); the physical ref
    # exports alongside as the binding, so re-platforming preserves catalog identity.
    semantic_uri: str = ""
    # REQ-1377: the registry tags on the domain itself, sorted; never put on its tables.
    tags: tuple[str, ...] = ()
    # REQ-1387 (ENDINGS ARE PUBLISHED): retired; its description says so.
    retired: bool = False


@dataclass
class ColumnAsset:  # REQ-1070
    ref: AssetRef
    name: str
    data_type: str
    description: str
    aliases: tuple[str, ...] = ()
    semantic_uri: str = ""  # REQ-1385: <table uri>#field:<business name>
    # REQ-2294: the URIs it was published under before a rename or a move, oldest first.
    previous_uris: tuple[str, ...] = ()
    # REQ-2171, REQ-2118: the subtype data_type registers as (inet, money, ...); None for none.
    subtype: str | None = None
    # REQ-1387 (ENDINGS ARE PUBLISHED): what a catalog is told of a retired column; None for one in
    # service.
    ending: str | None = None

    @property
    def consumer_name(self) -> str:
        """REQ-2158 (amended 2026-11-25): the name a data product's consumers query the column by,
        its SQL alias where one is set, otherwise its column name."""
        return self.aliases[0] if self.aliases else self.name


@dataclass
class TableAsset:  # REQ-1070
    ref: AssetRef
    name: str
    source_id: str
    domain_id: str | None
    description: str
    aliases: tuple[str, ...] = ()
    columns: list[ColumnAsset] = field(default_factory=list)
    semantic_uri: str = ""  # REQ-1385: provisa://<org>/<domain path>/tables/<business name>
    # REQ-2294: the URIs it was published under before a rename or a move, oldest first.
    previous_uris: tuple[str, ...] = ()
    # REQ-1652: the table's declared key columns, in declaration order -- what an engine-native
    # catalog publishes as the physical PRIMARY KEY and what a relationship's referenced end must be.
    primary_key: tuple[str, ...] = ()
    # REQ-1592: whether the table is marked a Data Product. Always True on a snapshot built for a
    # catalog publish, which exports nothing else; the model report builds over every registered
    # table and carries the flag as a column so a reviewer can filter on it in the spreadsheet.
    data_product: bool = False
    # REQ-1634: the data products the table is a member of, any number, in id order.
    product_ids: tuple[str, ...] = ()
    # REQ-2118: how fresh the table is kept -- its cache_ttl, else its source's (seconds; -1 never
    # expires); None when neither declares one, which a contract states as no freshness promise.
    cache_ttl: int | None = None
    # REQ-2118: a view (defined by SQL over other tables) rather than a table read from a source.
    is_view: bool = False
    # REQ-1093, REQ-2118: the table's declared UNIQUE constraints, each an ordered column set.
    unique_keys: tuple[tuple[str, ...], ...] = ()
    # REQ-2118: the data roles served at least one of its columns, and those holding a write
    # grant on it -- a contract's roles, read and write.
    readers: tuple[str, ...] = ()
    writers: tuple[str, ...] = ()
    # REQ-1387 (ENDINGS ARE PUBLISHED): what a catalog is told of a retired table; None for one in
    # service. ``retired_columns`` are the retired columns of a table in service, which reach
    # ``columns`` only in what a target holding them is sent (endings.for_target).
    ending: str | None = None
    retired_columns: list[ColumnAsset] = field(default_factory=list)

    @property
    def served_columns(self) -> list[ColumnAsset]:
        """The columns in service: what a contract promises. A retired one is not served."""
        return [column for column in self.columns if column.ending is None]


def listed(product: "DataProductAsset") -> bool:
    """Whether a catalog lists the product as published: while it is in service, live or
    deprecated (REQ-1634 STATUS). A draft is not yet listed; a retired one no longer is."""
    return product.status in ("live", "deprecated")


@dataclass
class DataProductAsset:  # REQ-1634
    """A named, owned bundle of member tables/views published as one catalog listing.

    ``members`` are the exported TableAssets the product lists as its members (REQ-1634: a table
    may be a member of several) — the
    same domain-alignment Provisa enforces at save time (a member's domain_id always equals
    ``domain_id`` here). A product with no exported members does not build: publishing an
    empty listing would tell the catalog about a product with nothing behind it. A retired
    product builds with none (REQ-1634 STATUS), so each catalog is told it is retired.
    """

    ref: AssetRef
    id: str
    name: str
    domain_id: str
    owner: OwnerRef | None
    description: str
    members: tuple[AssetRef, ...] = ()
    semantic_uri: str = ""
    # REQ-2294: the URIs it was published under before a rename or a move, oldest first.
    previous_uris: tuple[str, ...] = ()
    support_contact: str | None = None  # REQ-1635: Horizon Catalog org-listing manifest requirement
    # REQ-1659: the product's page in the org's UI, published as the listing's documentation link.
    documentation_url: str | None = None
    # REQ-2118: the rest of the product's ODPS fields, carried to every target in its own terms.
    team_role: str | None = None
    limitations: str = ""
    usage: str = ""
    version: str | None = None
    # REQ-1634 STATUS: draft, live, deprecated or retired; a product is listed while it is in
    # service (:func:`listed`).
    status: str = "draft"
    support: str | None = None
    custom_properties: dict[str, str] = field(default_factory=dict)
    # REQ-2118, REQ-2219: the owners' email addresses -- the product's owners in a catalog that
    # names owners by address (Dataplex), never a role-to-principal setting.
    owner_emails: tuple[str, ...] = ()
    # REQ-2118: the team role's holders' email addresses, as owner_emails is the owner role's.
    team_emails: tuple[str, ...] = ()
    # REQ-2118: when the product was created (ISO 8601, UTC); None where the caller read none.
    created_at: str | None = None
    # REQ-2118: the endpoints that observe and control the product, at the org's listing origin:
    # its lineage and the admin GraphQL API; None without a documentation base URL.
    lineage_url: str | None = None
    admin_api_url: str | None = None

    def odps_fields(self) -> dict[str, str]:
        """The product's ODPS fields that are set, by their ODPS names, for a target's own
        property bag (REQ-2118). The purpose is the product's description everywhere."""
        named = {
            "purpose": self.description,
            "ownerRole": self.owner.id if self.owner is not None else None,
            "teamRole": self.team_role,
            "limitations": self.limitations,
            "usage": self.usage,
            "version": self.version,
            "status": self.status,
            "support": self.support,
            "supportContact": self.support_contact,
        }
        fields = {k: v for k, v in named.items() if v}
        fields.update({f"custom.{k}": v for k, v in sorted(self.custom_properties.items())})
        return fields

    def described(self) -> str:
        """The purpose, followed by the product's other ODPS fields as a list, for a target whose
        data product has a description and no field for them (REQ-2118)."""
        labels = {
            "ownerRole": "Owner role",
            "teamRole": "Team role",
            "limitations": "Limitations",
            "usage": "Usage",
            "version": "Version",
            "status": "Status",
            "support": "Support",
            "supportContact": "Support contact",
        }
        fields = self.odps_fields()
        lines = [f"- {labels[k]}: {v}" for k, v in fields.items() if k in labels]
        lines += [
            f"- {k[len('custom.') :]}: {v}" for k, v in fields.items() if k.startswith("custom.")
        ]
        return "\n\n".join(part for part in (self.description, "\n".join(lines)) if part)


@dataclass
class SourceAsset:  # REQ-1070
    ref: AssetRef
    id: str
    source_type: str
    description: str
    semantic_uri: str = ""  # REQ-1385: provisa://<org>/sources/<source id>
    # REQ-2294: the URIs it was published under before a rename or a move, oldest first.
    previous_uris: tuple[str, ...] = ()
    # REQ-2118: the source's database -- a BigQuery source's GCP project, where its tables are.
    database: str = ""


@dataclass
class JunctionRef:  # REQ-1586
    """The associative table a junction-backed relationship traverses, as a catalog reference.

    ``type_column``/``type_value`` are the discriminator that splits one junction table into
    several edge types; both are None on a junction that backs a single relationship.
    """

    table: AssetRef
    source_column: str
    target_column: str
    type_column: str | None = None
    type_value: str | None = None


@dataclass
class RelationshipEdge:  # REQ-019, REQ-020, REQ-1070
    """An approved relationship, carrying its defining steward and version (REQ-020)."""

    id: str
    source: AssetRef
    target: AssetRef | None  # None for a computed (function-target) relationship
    source_column: str
    target_column: str
    cardinality: str
    alias: str | None
    owner: OwnerRef | None
    version: int
    needs_review: bool
    # REQ-1385: a relationship is a navigational field of its source concept —
    # <source table uri>#rel:<alias> (registry id when the edge has no alias).
    semantic_uri: str = ""
    # REQ-2294: the URIs it was published under before a rename or a move, oldest first.
    previous_uris: tuple[str, ...] = ()
    # REQ-1586: "direct" or "junction". A junction-backed edge reaches its target through an
    # associative table, so source_column and target_column are the two endpoint keys and NOT a
    # column pair a catalog can join on — kind is what tells a consumer to read ``via`` instead.
    kind: str = "direct"
    via: "JunctionRef | None" = None


@dataclass
class LineageEdge:  # REQ-939, REQ-942, REQ-1070
    """One column-level derivation.

    Derived from compiled queries and the MV DAG, not from a scanner — which is why
    ``transforms`` can name the operations applied rather than asserting a bare dependency.
    """

    upstream: AssetRef
    downstream: AssetRef
    transforms: tuple[str, ...] = ()


class GovernanceSignal(str, Enum):  # REQ-1071
    """The enforcement facts projected outward as catalog tags."""

    MASKED = "masked"
    RLS_RESTRICTED = "rls_restricted"
    VISIBILITY_RESTRICTED = "visibility_restricted"


@dataclass
class GovernanceTag:  # REQ-039, REQ-040, REQ-1071
    """An enforcement fact about one asset.

    Carries THAT the asset is governed and which rule governs it — never the rule body. A
    mask pattern or an RLS predicate is policy, and publishing it to an external catalog
    would put the bypass instructions next to the restricted asset.
    """

    asset: AssetRef
    signal: GovernanceSignal
    rule_id: str
    # Roles the restriction applies to, and roles exempt from it (those reading a column unmasked).
    # Naming who is restricted and who is not is an access fact the catalog needs; the rule
    # that computes the value is not. Both are recorded because neither implies the other —
    # an RLS rule names the role it filters, a mask names the roles it spares.
    restricted_roles: tuple[str, ...] = ()
    exempt_roles: tuple[str, ...] = ()


@dataclass
class ModelTag:  # REQ-1375, REQ-1377, REQ-1378
    """A steward-assigned registry tag on one asset or relationship edge.

    Exactly one of ``asset`` / ``relationship_id`` is set: assets (source/table/column)
    become vendor classifications, while relationship edges cannot carry classifications
    on Atlas and ride the governance document instead (REQ-1378 asymmetry).
    """

    tag_id: str
    is_system: bool
    asset: AssetRef | None = None
    relationship_id: str | None = None
    reason: str | None = None  # required for 'deprecated' at the mutation layer
    expires_on: str | None = None  # ISO date; planned removal for 'deprecated'
    # REQ-2145: the glossary term the column carries the tag through; None when the tag is on the
    # asset itself.
    term: str | None = None


@dataclass
class DataQualityOutcome:  # REQ-1443
    """What the most recent scan observed about one check.

    The results table is scan history (``scan_time`` is the watermark, so scans append), which
    makes the rows of the maximum ``scan_time`` the last execution — a fact the export reads back
    and publishes, so a catalog shows whether the check currently passes rather than only that it
    exists.

    ``status`` is the checker's own word (pass | fail | warn | error | skipped) plus ``never_run``
    for a contract registered but not yet scanned. That state is published, not omitted: "this
    column has a null check that has never executed" is precisely what a consumer needs to know,
    and dropping it would render an unrun check identical to a passing one. ``scan_id`` and
    ``scan_time`` are empty exactly when ``status`` is ``never_run``, since there is no scan to
    name.

    REQ-392: ``unreadable`` is a checker table the publishing role cannot read: governance refused
    the read, so the export cannot say what the last scan observed. It publishes with the
    refusal's client-safe ``reason`` (set exactly when ``status`` is ``unreadable``) and no scan,
    and the rest of the publish proceeds.
    """

    status: str
    scan_id: str = ""
    scan_time: datetime | None = None
    metric_value: float | None = None
    failed_rows: int | None = None
    reason: str | None = None

    NEVER_RUN = "never_run"
    UNREADABLE = "unreadable"

    @property
    def ran(self) -> bool:
        return self.status != DataQualityOutcome.NEVER_RUN

    @property
    def success(self) -> bool | None:
        """The boolean an OpenLineage assertion entry requires, or None when there is none.

        ``warn`` is not a success: the checker raised it because a threshold WAS breached, and
        only its severity is milder. Reporting it as passing would hide the breach behind the
        author's choice of how loudly to complain about it. ``error`` and ``skipped`` reached no
        verdict at all, and ``never_run`` never started, so all three are None rather than a
        failure that did not happen.
        """
        if self.status == "pass":
            return True
        if self.status in ("fail", "warn"):
            return False
        return None

    def as_document(self) -> dict[str, object]:
        """The outcome as the JSON object the Provisa-authored carriers embed.

        One shape for every catalog that has no native run-result surface (the Atlas governance
        document, the Collibra attribute, the OpenLineage Provisa facet), so a consumer reading
        Provisa's own carrier reads the same fields wherever it finds them.
        """
        return {
            "status": self.status,
            "scanId": self.scan_id,
            "scanTime": self.scan_time.isoformat() if self.scan_time is not None else None,
            "metricValue": self.metric_value,
            "failedRows": self.failed_rows,
            # REQ-392: why an unreadable outcome could not be read; no other status has one.
            **({"reason": self.reason} if self.reason is not None else {}),
        }


@dataclass(frozen=True)
class LatestOutcomes:  # REQ-1443, REQ-392
    """What a publish read back out of the checker tables.

    ``by_check`` is the last scan's verdicts, keyed the way a results row names its check:
    (target table, column name, check type). ``unreadable`` names, by results-table ref parts,
    each checker table governance refused to the publishing role, with its ``unreadable``
    outcome: every check that table reports on publishes that outcome, since no row of it could
    be read to say otherwise.
    """

    by_check: dict[tuple[str, str, str], DataQualityOutcome] = field(default_factory=dict)
    unreadable: dict[tuple[str, ...], DataQualityOutcome] = field(default_factory=dict)


@dataclass
class DataQualityAssertion:  # REQ-1443
    """One check a registered contract makes about a governed asset.

    Published on the OBSERVED asset — the table or column the checker scans — not on the table
    the outcomes land in. Every target catalog models it that way (OpenMetadata TestCase,
    DataHub Assertion, Collibra Data Quality Rule, Atlan DQ, the OpenLineage
    ``dataQualityAssertions`` facet): a consumer asks "is this column checked for nulls?" of the
    column, and hanging the answer off the results table would put it where nobody looks.

    ``results_table`` names where the outcomes DO land, so the two halves stay navigable in both
    directions; that table publishes as an ordinary table alongside, carrying the derived
    ``data_quality`` tag. ``definition`` is the check's own authored text in the checker's
    dialect — the same string :func:`provisa.dq.contract.contract_checks` reads back — because a
    normalized summary would describe a check the checker does not run.
    """

    asset: AssetRef
    checker: str  # soda | great_expectations
    check_type: str
    definition: str
    # fail | warn. Soda carries this as threshold.level; a GX expectation has no warn level at
    # all, so every GX assertion publishes as 'fail' — the dialect's own semantics, not a default.
    severity: str
    results_table: AssetRef
    # The last scan's verdict for this check, read back out of ``results_table``. Always present:
    # a check the scan never covered carries a ``never_run`` outcome rather than None, so every
    # adapter publishes a state instead of leaving the consumer to guess at an absence.
    outcome: DataQualityOutcome = field(
        default_factory=lambda: DataQualityOutcome(status=DataQualityOutcome.NEVER_RUN)
    )
    # REQ-2157: the products owning the check -- those its checker table is a member of
    # (REQ-1634: any number); empty for a checker table in none. Whose check it is follows from
    # this, never from which product the observed table belongs to: a product's check on its
    # member is its promise, on its input its expectation, and another product's check there is
    # neither.
    owner_product_ids: tuple[str, ...] = ()


#: REQ-1387 (ENDINGS ARE PUBLISHED): what opens every note Provisa writes of an ending, and how
#: it knows such a note for its own when the object returns to service.
ENDING_PREFIX = "[Retired in Provisa]"


def ending_note(reason: str | None, replaced_by: tuple[str, ...] = ()) -> str:  # REQ-1387
    """What a catalog is told of a retired object: that it is retired, the reason a person gave,
    and its successor only when a person named one."""
    parts = [ENDING_PREFIX]
    if reason:
        reason = " ".join(reason.split())  # one paragraph, so a note ends where it says
        parts.append(reason if reason.endswith((".", "!", "?")) else f"{reason}.")
    if replaced_by:
        parts.append(f"Replaced by {', '.join(replaced_by)}.")
    return " ".join(parts)


def noted(note: str | None, description: str) -> str:  # REQ-1387
    """``description`` opened by the ``note`` of an ending; as it is when there is none."""
    if note is None:
        return description
    return f"{note}\n\n{description}" if description else note


def unnoted(text: str) -> str:  # REQ-1387, REQ-2247
    """``text`` as a catalog holds it without the note of an ending (:func:`noted`): the note is
    Provisa's own, so it is no edit made in the catalog."""
    if not text.startswith(ENDING_PREFIX):
        return text
    return text.partition("\n\n")[2]


@dataclass
class GlossaryTermAsset:  # REQ-1387
    """One business-glossary term: the normalized vocabulary entry over the semantic layer.

    ``refs`` lists the published columns that mean this concept; a rooted term whose refs
    all point at withheld tables is withheld with them (the data_product filter rule), while
    an abstract term publishes on the strength of its edges alone. ``tables`` lists the
    published tables a Class term grounds (REQ-2141).

    ``role`` is the term's ontology role (REQ-2141): ``class`` when it grounds tables,
    ``property`` when it owns column refs, ``concept`` when it grounds neither. It decides
    what the term is assigned to in a catalog: a Class to its tables, a Property to its
    columns (REQ-1389).
    """

    term_id: int
    name: str
    definition: str | None
    is_abstract: bool
    deprecated: bool
    # REQ-1387, REQ-2144: the term's status -- an exported term was approved by a steward, so
    # approved, deprecated when a curator deprecated it since, or retired when it was taken out of
    # service -- for each catalog to map to its own (OpenMetadata Approved/Deprecated, Collibra Accepted/Deprecated, DataHub's deprecation).
    status: str
    # REQ-1387: its grounding, computed over what this export publishes: grounded,
    # grounded_pending or not_grounded.
    grounding: str
    status_reason: str | None = None
    retire_on: str | None = None  # ISO date
    refs: tuple[AssetRef, ...] = ()
    tables: tuple[AssetRef, ...] = ()
    role: str = "concept"  # class | property | concept
    experts: tuple[str, ...] = ()
    semantic_uri: str = ""  # REQ-1385: provisa://<org>/terms/<term name>
    # REQ-2294: the URIs it was published under before a rename or a move, oldest first.
    previous_uris: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()  # REQ-1591: the term's domains, sorted
    # REQ-1387 (ENDINGS ARE PUBLISHED): the names of the published terms a person named as a
    # retired term's successor; empty when none was named.
    replaced_by: tuple[str, ...] = ()

    @property
    def in_deprecation(self) -> bool:
        """REQ-2144, REQ-1387: deprecated in the catalogs -- a curator deprecated it (retired on
        ``retire_on``), or it is retired, which a catalog has no other word for. A term whose
        derivation lost its last column (``deprecated``) is never exported, so the status is what
        each catalog's deprecation reflects."""
        return self.status in ("deprecated", "retired")

    @property
    def described(self) -> str:
        """The definition as a catalog with no deprecation of its own for a term is sent it
        (REQ-1387): opened by the note of the ending when the term is retired."""
        definition = self.definition or ""
        if self.status != "retired":
            return definition
        return noted(ending_note(self.status_reason, self.replaced_by), definition)

    def deprecation_note(self, unstated: str) -> str:
        """What a catalog's deprecation says of this term: the reason a curator gave, or
        ``unstated`` for a deprecation given none; for a retired term that it is retired, why, and
        what replaced it when a person named it (REQ-1387)."""
        if self.status != "retired":
            return self.status_reason or unstated
        return ending_note(self.status_reason, self.replaced_by)

    def assigned_to(self) -> tuple[AssetRef, ...]:
        """The published assets a catalog assigns this term to (REQ-1389): a Class its tables,
        a Property its columns, a Concept nothing. A Class also holds its tables' key columns
        (REQ-2141, KEYS ON THE CLASS), and each is linked to it as its grounded term
        (REQ-2238)."""
        if self.role == "class":
            return (*self.tables, *self.refs)
        if self.role == "property":
            return self.refs
        return ()


@dataclass(frozen=True)
class GroundedTerm:  # REQ-2238
    """One term an agent may see (``core.glossary.agent_view``), over what this export publishes.

    ``status`` is ``approved``, ``draft`` for a defined draft on a path holding an approved term,
    or ``hop`` for an undefined term on such a path (or one withheld by ``export_excluded``),
    which carries no name, definition or URI: it only keeps a route's shape. ``refs`` and
    ``tables`` are the published columns and tables it holds; ``paths`` its routes down to data,
    each a run of term ids ending at the first term holding a binding.
    """

    term_id: int
    name: str | None
    definition: str | None
    status: str  # approved | draft | hop
    semantic_uri: str
    role: str  # class | property | concept
    refs: tuple[AssetRef, ...] = ()
    tables: tuple[AssetRef, ...] = ()
    paths: tuple[tuple[int, ...], ...] = ()
    # REQ-2237: the IRI of the imported concept the term is, and what that ontology stated about
    # it that a term does not model (provisa/ontology_import/kept.py); a hop carries neither.
    iri: str | None = None
    statements: tuple[dict[str, Any], ...] = ()
    # REQ-2243: how the measure the term names is computed; a hop carries none.
    calculation_method: str | None = None

    @property
    def named(self) -> bool:
        return self.status != "hop"


@dataclass
class GlossaryTermEdge:  # REQ-1387
    """A typed relationship between two published terms (closed enum set)."""

    from_term_id: int
    to_term_id: int
    rel_type: str  # KIND_OF | RELATED_TO | PART_OF | SYNONYM_OF | VALID_VALUE_OF |
    # DERIVED_FROM | REPLACES | PREFERRED_TERM_FOR | TRANSLATION_OF | ANTONYM_OF


@dataclass
class GlossaryAxiom:  # REQ-2163
    """One RDFS/OWL/SKOS statement the ontology makes about a published term (ontology._axioms):
    its object a term, an IRI or a literal -- exactly one is set."""

    subject_term_id: int
    predicate: str
    object_term_id: int | None
    object_iri: str | None
    object_literal: str | None


@dataclass(frozen=True)
class ServingEndpoints:  # REQ-2118
    """Where a consumer reads the org's data products: the host its pgwire, Flight SQL and gRPC
    listeners are reached at (each port None when that listener is off), the HTTP origin, and
    the path of each query surface mounted under it (system_health.HTTP_SURFACES). A contract
    names them as its servers."""

    hostname: str
    database: str
    http_origin: str
    pgwire_port: int | None = None
    flight_port: int | None = None
    grpc_port: int | None = None
    http_paths: Mapping[str, str] = field(default_factory=dict)


def term_note(term: GroundedTerm | None) -> str:
    """A column comment's note naming its grounded term and the term's definition (REQ-2238), a
    draft marked so -- for a catalog with no glossary to link the column to; empty for a column
    with none."""
    if term is None:
        return ""
    marker = f"[provisa:term {term.name}{' draft' if term.status == 'draft' else ''}]"
    return f"{marker} {term.definition}" if term.definition else marker


def column_terms(grounded_terms: "Iterable[GroundedTerm]") -> dict[str, GroundedTerm]:
    """Each published column's grounded term, by the column's fqn (REQ-2238): the term holding
    it, when an agent may see that term by name. A column whose term is a hop, or out of an
    agent's sight, names none."""
    return {ref.fqn(): term for term in grounded_terms if term.named for ref in term.refs}


@dataclass(frozen=True)
class OfferExport:  # REQ-2180
    """One offer of a data product as the exports write it: its terms, and its contract on each
    dataset by the dataset's address (``TableAsset.ref.fqn()``). ``freshness`` is the product's
    (seconds), written once on it; None: each dataset's own."""

    name: str
    role_id: str
    data_level: str
    dq_results: bool
    profiles: bool
    open: bool
    duration_days: int | None
    contracts: Mapping[str, OfferContract]
    freshness: int | None = None


@dataclass(frozen=True)
class ColumnProfile:  # REQ-1953
    """One published column's measurements in a table's latest profile, as the role a catalog is
    published as reads them. A value the profile does not show that role (a masked or PII-tagged
    column's minimum, maximum and moments) is None, as is a measure the run did not take."""

    name: str
    row_count: int | None = None
    null_count: int | None = None
    null_share: float | None = None
    distinct_count: int | None = None
    distinct_ratio: float | None = None
    min_value: str | None = None
    max_value: str | None = None
    mean: float | None = None
    stddev: float | None = None
    variance: float | None = None


@dataclass(frozen=True)
class TableProfile:  # REQ-1953
    """A product member's latest successful profile, as the role a catalog is published as reads
    it: a measurement, never a verdict. ``run_time`` is the run's own time, so republishing the
    same run restates it rather than claiming a new one."""

    table: AssetRef
    run_id: str
    run_time: datetime
    row_count: int | None
    columns: tuple[ColumnProfile, ...]


@dataclass(frozen=True)
class MatchRule:  # REQ-2375
    """How many source rows one source column brought into an entity's records by one rule, and the
    least and greatest score they were matched with. ``table`` is None where this catalog is not
    sent the place: the rule is told and the place withheld. ``column`` is None there and for a rule
    that compares no one column; ``key_space`` is an identifier's kind."""

    table: AssetRef | None
    column: AssetRef | None
    rule: str
    key_space: str | None
    rows: int
    least_score: float
    greatest_score: float


@dataclass(frozen=True)
class RecordRules:  # REQ-2375
    """Why the source rows of the records an adopted view holds belong to them, as the role a
    catalog is published as reads it. It holds no row's value, key or name: a catalog is sent
    facts of a model (REQ-1385), and the rows themselves are for the record view. ``unreadable``
    says why that role was refused the read (REQ-392), with no rule told. ``failure``: what the
    read failed with, for the entry's own publish to report; the catalog is not sent it."""

    view: AssetRef
    entity: str
    rules: tuple[MatchRule, ...] = ()
    unreadable: str | None = None
    failure: str | None = None

    def as_document(self) -> dict[str, Any]:
        """The one wire shape every carrier of a Provisa-authored document sends."""
        return {
            "entity": self.entity,
            **({"unreadable": self.unreadable} if self.unreadable is not None else {}),
            "rules": [
                {
                    "rule": r.rule,
                    "table": r.table.fqn() if r.table is not None else None,
                    "column": r.column.fqn() if r.column is not None else None,
                    "keySpace": r.key_space,
                    "rows": r.rows,
                    "minScore": r.least_score,
                    "maxScore": r.greatest_score,
                }
                for r in self.rules
            ],
        }


@dataclass(frozen=True)
class EnvironmentStage:  # REQ-2261
    """An environment's name and the stage it declares (production | preprod | test |
    development) when a snapshot was read."""

    name: str
    stage: str


@dataclass
class MetadataSnapshot:  # REQ-1070
    """Everything Provisa publishes about one org at one moment.

    The same structure serves both publish paths (REQ-1072): a full snapshot for the scheduled
    reconcile, and a snapshot narrowed to the changed assets for the event path.
    """

    org_id: str
    sources: list[SourceAsset] = field(default_factory=list)
    domains: list[DomainAsset] = field(default_factory=list)
    tables: list[TableAsset] = field(default_factory=list)
    data_products: list[DataProductAsset] = field(default_factory=list)  # REQ-1634
    relationships: list[RelationshipEdge] = field(default_factory=list)
    lineage: list[LineageEdge] = field(default_factory=list)
    governance_tags: list[GovernanceTag] = field(default_factory=list)
    model_tags: list[ModelTag] = field(default_factory=list)  # REQ-1377/1378
    glossary_terms: list[GlossaryTermAsset] = field(default_factory=list)  # REQ-1387
    glossary_edges: list[GlossaryTermEdge] = field(default_factory=list)  # REQ-1387
    # REQ-1387 (ENDINGS ARE PUBLISHED): the retired terms, and the REPLACES edges naming what
    # succeeds them. Apart from ``glossary_terms``, which is what is in service: a target is sent
    # those an earlier publish put in it (endings.for_target).
    retired_terms: list[GlossaryTermAsset] = field(default_factory=list)
    retired_term_edges: list[GlossaryTermEdge] = field(default_factory=list)
    # The retired tables, the sources they sit in, and the retired domains they sit in.
    retired_tables: list[TableAsset] = field(default_factory=list)
    retired_table_sources: list[SourceAsset] = field(default_factory=list)
    retired_domains: list[DomainAsset] = field(default_factory=list)
    glossary_axioms: list[GlossaryAxiom] = field(default_factory=list)  # REQ-2163
    # REQ-2238: the terms an agent may see, named or as hops, and the edges between them. What a
    # data product's exports name as each field's grounded term.
    grounded_terms: list[GroundedTerm] = field(default_factory=list)
    grounded_edges: list[GlossaryTermEdge] = field(default_factory=list)
    assertions: list[DataQualityAssertion] = field(default_factory=list)  # REQ-1443
    # REQ-1943, REQ-2118: the ids of the tags whose Sensitive data option is set; a column
    # carrying one is sensitive, its contract classification confidential.
    sensitive_tags: frozenset[str] = frozenset()
    # REQ-2118: where a consumer reads the products; None when the caller names none.
    endpoints: ServingEndpoints | None = None
    # REQ-2180: each product's offers, by product id, with the contracts derived from them: what
    # its output ports are, and what another product's input port on its datasets names.
    offers: Mapping[str, tuple[OfferExport, ...]] = field(default_factory=dict)
    # REQ-2261: the environment the snapshot was read in and the stage it declares, so a catalog
    # can tell production assets from others. Set by the publish path (publishing.org_snapshot)
    # from the environment registry; None only where no environment registry exists -- a
    # deployment without a control plane, or a snapshot built outside a publish.
    environment: "EnvironmentStage | None" = None
    # REQ-2294: the URI of every table and column in the model, published or not: none of them is
    # a previous URI of another object. Read by previous_uris alone; no catalog is sent it.
    model_uris: frozenset[str] = frozenset()
    # REQ-697, REQ-1649: whether this snapshot's URIs name the org. A single-tenant deployment's
    # do not, while org_id above is always the real one.
    org_in_uris: bool = True
    # REQ-1953: each published product member's latest profile, as the role the catalog is
    # published as reads it. Set by the publish path per catalog entry (publishing.for_entry);
    # empty on a snapshot built outside one.
    profiles: list[TableProfile] = field(default_factory=list)
    # REQ-2375: for each published view holding an entity's golden records, the rules its source
    # rows belong by, as the same role reads them; set and empty as ``profiles`` is.
    record_rules: list[RecordRules] = field(default_factory=list)

    def rules_of(self, table: TableAsset) -> RecordRules | None:
        """The rules the rows of the records ``table`` holds belong by; None for a table that
        holds no entity's."""
        return next((r for r in self.record_rules if r.view == table.ref), None)

    @property
    def uri_org_id(self) -> str | None:  # REQ-697, REQ-1649
        """The org segment of this snapshot's semantic URIs: what an adapter that builds a URI, or
        matches one by its prefix, passes to ``provisa.core.model_uri``. None names no org."""
        return self.org_id if self.org_in_uris else None

    def columns(self) -> list[ColumnAsset]:
        return [column for table in self.tables for column in table.columns]

    def column_terms(self) -> dict[str, GroundedTerm]:
        """Each published column's grounded term, by the column's fqn (REQ-2238)."""
        return column_terms(self.grounded_terms)

    def terms_reached(
        self, product: DataProductAsset
    ) -> tuple[list[GroundedTerm], list[GlossaryTermEdge]]:
        """The terms ``product`` reaches (REQ-2238): every term, named or hop, on an agent's path
        down to one of its members' columns or tables, and the edges between them."""
        members = {member.parts for member in product.members}
        by_id = {term.term_id: term for term in self.grounded_terms}

        def bound_in_product(term_id: int) -> bool:
            end = by_id[term_id]
            return any(ref.parts[:3] in members for ref in (*end.refs, *end.tables))

        reached: set[int] = set()
        for term in self.grounded_terms:
            for path in term.paths:
                if bound_in_product(path[-1]):
                    reached.update(path)
        terms = [term for term in self.grounded_terms if term.term_id in reached]
        edges = [
            edge
            for edge in self.grounded_edges
            if edge.from_term_id in reached and edge.to_term_id in reached
        ]
        return terms, edges

    def container_sources(self) -> list[SourceAsset]:
        """The sources, and the derived layer a view is read from (REQ-2119).

        A view's source is Provisa's own derived sentinel, not a federated source, so it is not
        among ``sources``. A catalog that seats every table in a source container (Atlas's
        provisa_source composition, OpenMetadata's service and database) refuses a table with
        none, so the views are seated in a container for that layer.
        """
        from provisa.api.metadata_export.refs import source_uri

        known = {source.id for source in self.sources}
        derived = sorted({t.ref.parts[0] for t in self.tables if t.is_view} - known)
        return [
            *self.sources,
            *(
                SourceAsset(
                    ref=AssetRef(kind=AssetKind.SOURCE, parts=(source_id,)),
                    id=source_id,
                    source_type="derived",
                    description="Views Provisa defines over its governed tables.",
                    semantic_uri=source_uri(self.uri_org_id, source_id),
                )
                for source_id in derived
            ),
        ]

    def asset_count(self) -> dict[str, int]:
        return {
            AssetKind.SOURCE.value: len(self.sources),
            AssetKind.DOMAIN.value: len(self.domains),
            AssetKind.TABLE.value: len(self.tables),
            AssetKind.COLUMN.value: len(self.columns()),
        }


def previous_uris_payload(edge: RelationshipEdge) -> dict[str, list[str]]:  # REQ-2294
    """An exported relationship's previous URIs, beside its ``uri``; nothing when it has none."""
    return {"previousUris": list(edge.previous_uris)} if edge.previous_uris else {}


def junction_payload(edge: RelationshipEdge) -> dict:  # REQ-1586
    """The junction half of an exported relationship, in the shape every adapter emits.

    ``kind`` always ships so a consumer can tell the two edge shapes apart without inspecting
    the rest of the payload; ``via`` ships only on a junction-backed edge.
    """
    payload: dict = {"kind": edge.kind}
    if edge.via is not None:
        payload["via"] = {
            "table": edge.via.table.fqn(),
            "sourceColumn": edge.via.source_column,
            "targetColumn": edge.via.target_column,
            "typeColumn": edge.via.type_column,
            "typeValue": edge.via.type_value,
        }
    return payload
