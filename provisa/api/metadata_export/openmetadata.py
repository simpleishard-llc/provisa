# Copyright (c) 2026 Kenneth Stott
# Canary: 4e83c9a1-70d6-4b25-8f19-6a2c5d0e7b34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""OpenMetadata adapter — the standards-first asset target (REQ-1069).

OpenMetadata's ingestion API is entity-shaped rather than event-shaped, so the snapshot maps
onto its hierarchy: a database service per Provisa source, a database and schema under it, a
table per governed table with its columns inline, and a domain per Provisa domain. Every PUT
is an upsert keyed by ``fullyQualifiedName``, which is what makes the scheduled reconcile
(REQ-1072) idempotent — republishing an unchanged snapshot is a no-op on the target.

Provisa's own concepts map onto OpenMetadata's:

* a domain steward becomes the entity's ``owner``;
* a governance signal becomes a ``tag`` under the ``Provisa`` classification, carrying the
  signal and the rule id but never the rule body (REQ-1071);
* an approved relationship becomes a table-level ``extension`` entry, because OpenMetadata
  models constraints it discovered, not joins a steward approved, and forcing one into
  ``tableConstraints`` would assert a physical foreign key that may not exist.

Column lineage goes to ``/api/v1/lineage`` in OpenMetadata's own ``columnsLineage`` shape —
the same edges the OpenLineage adapter emits, addressed by FQN instead of namespace+name.
"""

# Requirements: REQ-1068, REQ-1069, REQ-1070, REQ-1071, REQ-1387, REQ-1389, REQ-1953

# REQ-1389 — vendor-id tracking and succession on physical re-address. OpenMetadata's
# upsert is keyed on ``fullyQualifiedName`` (service.database.schema.table), and PATCH
# cannot rename or re-parent a table: the documented PATCH-updatable fields are
# "description, displayName, owners, tags, retentionPeriod, columns, domain, and extension"
# — ``name`` and ``databaseSchema`` are not among them
# (https://docs.open-metadata.org/v1.12.x/api-reference/data-assets/tables/update), and the
# server's ``EntityRepository.restorePatchAttributes`` silently restores ``name`` unless the
# entity type opts into ``renameAllowed`` — which ``TableRepository`` does not
# (https://github.com/open-metadata/OpenMetadata/blob/main/openmetadata-service/src/main/
# java/org/openmetadata/service/jdbi3/EntityRepository.java). A PATCH-by-id rebind is
# therefore impossible; the fallback is SUCCESSION: the exporter captures each table's
# entity UUID at publish time, and when the stored binding shows the FQN changed it reads
# the OLD entity by that UUID, carries its human enrichment (steward tags, extension,
# owners and the carried PUT-body fields) onto the NEW entity's first publish, and marks
# the old entity's description as superseded — pointing at the new FQN and the Provisa URN.
# Publish still never deletes.

# REQ-1387 — business-glossary publishing. Terms publish ONLY into a Provisa-owned
# glossary (name ``provisa_<org>``, created idempotently via PUT /v1/glossaries); no other
# glossary is ever read, written, or deleted, and a term's absence from the snapshot never
# deletes it — removal inside the catalog is a steward's call. Unlike tables,
# ``GlossaryTermRepository`` sets ``renameAllowed = true`` and its updater moves name and
# parent together (``updateNameAndParent`` / ``updateParent``,
# https://github.com/open-metadata/OpenMetadata/blob/main/openmetadata-service/src/main/
# java/org/openmetadata/service/jdbi3/GlossaryTermRepository.java), so a re-addressed term
# is REBOUND by PATCHing the stored UUID instead of the table adapter's succession.
# ``CreateGlossaryTerm`` carries no status field, so the deprecated flag lands as a PATCH
# of ``/entityStatus`` after the upsert. Term-to-asset assignment is HUMAN-OWNED
# (REQ-1389) and is never written.

from __future__ import annotations

import json

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from hashlib import sha256
from typing import TYPE_CHECKING, Any

import httpx

from provisa.api.catalog_import.reader import BroaderTerm, CatalogReader, CatalogTerm
from provisa.core.http_failure import describe_http_failure
from provisa.api.metadata_export.provider import (
    AssetError,
    AssetRefStub,
    MetadataExport,
    PublishResult,
)
from provisa.api.metadata_export.model import (
    AssetKind,
    DataQualityOutcome,
    GlossaryTermAsset,
    junction_payload,
    previous_uris_payload,
)
from provisa.api.metadata_export.refs import glossary_uri
from provisa.api.metadata_export.registry import register_provider
from provisa.api.metadata_export import sync_values as sv
from provisa.security import sandbox_egress  # REQ-2006: held to public destinations
from provisa.core.glossary import NOT_GROUNDED

if TYPE_CHECKING:
    from provisa.api.metadata_export.model import (
        AssetRef,
        ColumnAsset,
        DataProductAsset,
        DataQualityAssertion,
        MetadataSnapshot,
        TableAsset,
        TableProfile,
    )

# The classification every Provisa-projected tag lives under, so a catalog admin can tell
# governance Provisa enforces from tags applied inside OpenMetadata.
CLASSIFICATION = "Provisa"

# OpenMetadata addresses a table as service.database.schema.table. Provisa's source maps to
# the service, and the source's own name repeats as the database: Provisa federates a source
# as one logical database, and inventing a second level would address a database that the
# governed config never names.
_DEFAULT_DATABASE = "default"

# OpenMetadata stores an email on every user. A Provisa steward is an identity in Provisa's own
# directory rather than a mailbox, so an id that is not already an address is qualified with the
# RFC 2606 reserved domain — a synthesized address under a real domain would reach somebody.
_STEWARD_EMAIL_DOMAIN = "provisa.invalid"

# The custom property approved relationships are stored under, and its value shape. It is a
# `string` holding a JSON array rather than OpenMetadata's own `table-cp` property, which caps a
# table at three columns — an approved relationship carries eight fields, so a table-cp form
# would have to drop five of them.
RELATIONSHIP_PROPERTY = "provisaRelationships"

# REQ-2261: the custom properties a table carries the environment it was published from and that
# environment's stage under, so a catalog can tell production assets from others. Neither is
# written when the snapshot names no environment.
ENVIRONMENT_PROPERTY = "provisaEnvironment"
STAGE_PROPERTY = "provisaStage"

# REQ-2294: the table custom property holding the Provisa URIs the table was published under
# before a rename or a move; its current one is the table's sourceUrl.
PREVIOUS_URIS_PROPERTY = "provisaPreviousUris"

# REQ-2375: the table custom property holding, for a view of an entity's golden records, the rules
# its source rows belong by.
RECORD_RULES_PROPERTY = "provisaRecordRules"

# Every table custom property Provisa authors, each with the description it is declared with. Each
# tracks the snapshot, its removal included; a steward's own properties stand.
TABLE_PROPERTIES = {
    RELATIONSHIP_PROPERTY: "Relationships a Provisa steward approved on this table, as a JSON array.",
    ENVIRONMENT_PROPERTY: "The Provisa environment this table was published from.",
    PREVIOUS_URIS_PROPERTY: "The Provisa URIs this table had before, as a JSON array.",
    RECORD_RULES_PROPERTY: "The rules by which source rows belong to the records this table holds, as JSON.",
    STAGE_PROPERTY: "The stage of the Provisa environment this table was published from.",
}

# REQ-2141: the custom property every Provisa glossary term carries its ontology role under, and
# the group terms the roles' top-level terms sit beneath (OpenMetadata's glossary has no node
# other than a term, so a role's group is a term of the Provisa glossary). A term with a KIND_OF
# parent stays beneath that parent, so the KIND_OF tree is kept whole.
ROLE_PROPERTY = "provisaRole"
ROLE_GROUPS = {
    "class": ("Classes", "Terms whose instances are the rows of the tables they ground."),
    "property": ("Properties", "Terms that name the values of the columns they ground."),
    "concept": ("Concepts", "Terms grounded in no table or column, related to those that are."),
}

# REQ-1389: PUT-body fields of a table the exporter never authors. A PUT replaces the fields
# sent — and clears the ones it does not send — so anything live under these keys would be
# destroyed by a publish that stayed silent about them. They are carried through verbatim
# from the live entity; Provisa never writes them of its own accord.
_CARRIED_TABLE_FIELDS = (
    "owners",
    "tableType",
    "tableConstraints",
    "tablePartition",
    "retentionPeriod",
    "certification",
    "lifeCycle",
)

# REQ-1387: how the Provisa-owned glossary presents itself in the catalog. The NAME is the
# stable per-org key the upsert is addressed by; the display name is what a catalog user
# sees.
GLOSSARY_DISPLAY_NAME = "Provisa Glossary"

# REQ-1387: PUT-body fields of a glossary term the exporter never authors — reviewers,
# tags, owners, references, style and custom extensions are steward curation inside
# OpenMetadata, carried through verbatim so the fqn-keyed upsert cannot wipe them
# (same single-writer discipline as ``_CARRIED_TABLE_FIELDS``, REQ-1389).
_CARRIED_TERM_FIELDS = ("tags", "reviewers", "owners", "references", "style", "extension")

# REQ-1443: how each Provisa checker names itself in OpenMetadata's TestPlatform enum. The
# enum already carries both, so a published test case reports the engine that actually runs it
# instead of implying OpenMetadata executes it.
_TEST_PLATFORMS = {"soda": "Soda", "great_expectations": "GreatExpectations"}

_KIND_OF = "KIND_OF"
_SYNONYM_OF = "SYNONYM_OF"


def _glossary_name(org_id: str) -> str:
    return f"provisa_{org_id}"


@dataclass(frozen=True)
class Entity:  # REQ-1069
    """One upsert: which OpenMetadata collection, what body, and the asset it is about."""

    # The union AssetError.asset carries, for the same reason: an upsert may be about a
    # target-side object that is not a Provisa asset (a classification, a tag, a service).
    asset: AssetRef | AssetRefStub
    path: str
    kind: str
    body: dict[str, Any]
    # The steward this entity is owned by. OpenMetadata addresses an owner by the UUID it
    # assigned the user, which only the server knows, so :meth:`publish` substitutes the id it
    # got back when it upserted that user.
    owned_by: str | None = None
    # How the body is sent: an upsert is a PUT; a test result is a POST of a new one.
    method: str = "PUT"
    # REQ-2118: the table a data contract attaches to, by its OpenMetadata FQN. Its import takes
    # the table's server-assigned id, which only the table's own upsert returns.
    for_table: str | None = None
    # REQ-1634: a data product's member tables, by OpenMetadata FQN. OpenMetadata 2 ignores a
    # data product body's ``assets``; members are attached through its bulk asset calls, by the
    # ids the tables' own upserts return.
    members: tuple[str, ...] = ()


def _service_fqn(source_id: str) -> str:
    return source_id


def _database_fqn(source_id: str) -> str:
    return f"{source_id}.{_DEFAULT_DATABASE}"


def _schema_fqn(table: TableAsset) -> str:
    source_id, schema_name, _ = table.ref.parts
    return f"{_database_fqn(source_id)}.{schema_name}"


def _service_and_database(asset: AssetRef, source_id: str, description: str) -> list[Entity]:
    """A source's database service and its one database."""
    return [
        Entity(
            asset=asset,
            path="/api/v1/services/databaseServices",
            kind="service",
            body={
                "name": _service_fqn(source_id),
                "serviceType": "CustomDatabase",
                "description": description,
                # The connection is Provisa's, not the catalog's: OpenMetadata must never
                # be handed credentials to the underlying source, because Provisa is the
                # only path on which governance is enforced.
                "connection": {
                    "config": {
                        "type": "CustomDatabase",
                        "sourcePythonClass": "provisa.metadata_export",
                    }
                },
            },
        ),
        Entity(
            asset=asset,
            path="/api/v1/databases",
            kind="database",
            body={"name": _DEFAULT_DATABASE, "service": _service_fqn(source_id)},
        ),
    ]


def _table_fqn(table: TableAsset) -> str:
    return f"{_schema_fqn(table)}.{table.ref.parts[-1]}"


def _member_fqn(ref: AssetRef) -> str:
    """A data product member's OpenMetadata FQN, from its table ref (source, schema, table)."""
    source_id, schema_name, table_name = ref.parts
    return f"{_database_fqn(source_id)}.{schema_name}.{table_name}"


def _column_fqn(table: TableAsset, column_name: str) -> str:
    return f"{_table_fqn(table)}.{column_name}"


def _steward_email(steward_id: str) -> str:
    """The address OpenMetadata stores for a steward, derived from the Provisa identity.

    An id that is already an address is published as it stands; anything else is qualified
    with the reserved domain (see ``_STEWARD_EMAIL_DOMAIN``).
    """
    if "@" in steward_id:
        return steward_id
    return f"{steward_id}@{_STEWARD_EMAIL_DOMAIN}"


def _tag_label(tag_fqn: str) -> dict[str, Any]:
    # ``Automated``: the label came from an upstream system, not from a human curating it in
    # OpenMetadata, so a catalog admin can tell Provisa-enforced governance from local edits.
    return {
        "tagFQN": tag_fqn,
        "source": "Classification",
        "labelType": "Automated",
        "state": "Confirmed",
    }


def _glossary_label(term_fqn: str) -> dict[str, Any]:
    """A term-to-asset assignment Provisa makes (REQ-1389): ``Automated``, so it reads as the
    system's and a steward's own ``Manual`` assignment of the same term stays theirs."""
    return {
        "tagFQN": term_fqn,
        "source": "Glossary",
        "labelType": "Automated",
        "state": "Confirmed",
    }


@dataclass
class GlossaryOutcome:  # REQ-1387, REQ-1389
    """What the glossary pass leaves the table pass: whether Provisa's glossary exists this
    publish, each upserted term's FQN by term id, and the FQNs whose upsert failed."""

    glossary: str
    ok: bool = False
    term_fqns: dict[int, str] = dataclass_field(default_factory=dict)
    failed: set[str] = dataclass_field(default_factory=set)

    def owns(self, label: dict[str, Any]) -> bool:
        """Whether a live label is one of Provisa's own assignments, tracked to the snapshot.

        Only an ``Automated`` glossary label on a term in Provisa's glossary is Provisa's, and
        only while that glossary was reached this publish and the term's upsert did not fail:
        an assignment is never withdrawn because a request failed.
        """
        fqn = str(label.get("tagFQN", ""))
        return (
            self.ok
            and label.get("source") == "Glossary"
            and label.get("labelType") == "Automated"
            and fqn.startswith(f"{self.glossary}.")
            and fqn not in self.failed
        )


def _live_description(live: dict[str, Any]) -> str:
    """A live entity's description. OpenMetadata leaves ``description`` out of an entity that has
    none; that absence is the empty description Provisa publishes for one (REQ-2247)."""
    return str(live["description"]) if live.get("description") is not None else ""


def _live_labels(
    labels: list[dict[str, Any]] | None, term_names: dict[str, str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A live entity's tags and glossary links, in Syncing's neutral form (REQ-2247)."""
    tags, links = [], []
    for label in labels or []:
        fqn = str(label.get("tagFQN", ""))
        if label.get("source") == "Glossary":
            links.append(term_names.get(fqn, fqn))
        elif not fqn.startswith(f"{CLASSIFICATION}."):
            tags.append(fqn)
    return sv.names(tags), sv.names(links)


def _live_table_values(
    table: TableAsset, live: dict[str, Any], term_names: dict[str, str]
) -> list[sv.SyncValue]:
    """One live table's values, addressed by the snapshot table's Provisa names (REQ-2247)."""
    group = table.ref.fqn()
    tags, links = _live_labels(live.get("tags"), term_names)
    owners = sv.names(o["name"] for o in live.get("owners") or [] if o.get("name"))
    values = [
        sv.SyncValue(sv.DESCRIPTION, group, group, _live_description(live)),
        sv.SyncValue(sv.OWNER, group, group, owners),
        sv.SyncValue(sv.TAG, group, group, tags),
        sv.SyncValue(sv.GLOSSARY_LINK, group, group, links),
    ]
    live_columns = {c.get("name"): c for c in live.get("columns") or []}
    for column in table.columns:
        live_column = live_columns.get(column.name)
        if live_column is None:
            continue
        obj = column.ref.fqn()
        tags, links = _live_labels(live_column.get("tags"), term_names)
        values += [
            sv.SyncValue(sv.COLUMN_DESCRIPTION, group, obj, _live_description(live_column)),
            sv.SyncValue(sv.TAG, group, obj, tags),
            sv.SyncValue(sv.GLOSSARY_LINK, group, obj, links),
        ]
    return values


def _assign_terms(snapshot: MetadataSnapshot, entities: list[Entity], outcome: GlossaryOutcome):
    """Label each table and column with the terms assigned to it (REQ-1389): a Class term on
    the tables it grounds, a Property term on its columns."""
    by_table: dict[str, list[str]] = {}
    by_column: dict[tuple[str, str], list[str]] = {}
    for term in snapshot.glossary_terms:
        fqn = outcome.term_fqns.get(term.term_id)
        if fqn is None:
            continue
        for ref in term.assigned_to():
            if ref.kind == AssetKind.TABLE:
                by_table.setdefault(ref.fqn(), []).append(fqn)
            else:
                table_fqn = ".".join(ref.parts[:-1])
                by_column.setdefault((table_fqn, ref.parts[-1]), []).append(fqn)
    for entity in entities:
        if entity.kind != "table":
            continue
        table_fqn = entity.asset.fqn()
        for fqn in sorted(by_table.get(table_fqn, [])):
            entity.body.setdefault("tags", []).append(_glossary_label(fqn))
        for column in entity.body["columns"]:
            for fqn in sorted(by_column.get((table_fqn, column["name"]), [])):
                column.setdefault("tags", []).append(_glossary_label(fqn))


def _governance_tag_fqns(snapshot: MetadataSnapshot, asset_fqn: str) -> list[str]:
    return sorted(
        {
            f"{CLASSIFICATION}.{tag.signal.value}"
            for tag in snapshot.governance_tags
            if tag.asset.fqn() == asset_fqn
        }
    )


def _classification_entities(snapshot: MetadataSnapshot) -> list[Entity]:
    """The classification and one tag per signal actually present.

    Tags are created before the assets that reference them; OpenMetadata rejects a tag label
    whose tag does not exist, so seeding them is what keeps a first publish from failing on
    every governed table at once.
    """
    signals = sorted({tag.signal.value for tag in snapshot.governance_tags})
    if not signals:
        return []
    root = AssetRefStub(CLASSIFICATION)
    entities = [
        Entity(
            asset=root,
            path="/api/v1/classifications",
            kind="classification",
            body={
                "name": CLASSIFICATION,
                "description": "Governance Provisa enforces on the upstream federated data.",
            },
        )
    ]
    entities.extend(
        Entity(
            asset=AssetRefStub(f"{CLASSIFICATION}.{signal}"),
            path="/api/v1/tags",
            kind="tag",
            body={
                "classification": CLASSIFICATION,
                "name": signal,
                "description": f"Provisa enforces a {signal.replace('_', ' ')} policy here.",
            },
        )
        for signal in signals
    )
    return entities


def _column_body(
    snapshot: MetadataSnapshot, table: TableAsset, column: ColumnAsset
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": column.name,
        # OpenMetadata requires a dataType from its own enum; the source type is preserved
        # verbatim in dataTypeDisplay so nothing about the column's real type is lost.
        "dataType": "UNKNOWN",
        "dataTypeDisplay": column.data_type,
        "description": column.description,
    }
    if column.aliases:
        body["displayName"] = column.aliases[0]
    tag_fqns = _governance_tag_fqns(snapshot, _to_provisa_fqn(table, column.name))
    if tag_fqns:
        body["tags"] = [_tag_label(fqn) for fqn in tag_fqns]
    return body


def _to_provisa_fqn(table: TableAsset, column_name: str) -> str:
    """A column's Provisa address, which is how governance tags are keyed."""
    return f"{table.ref.fqn()}.{column_name}"


def _table_entity(snapshot: MetadataSnapshot, table: TableAsset) -> Entity:
    body: dict[str, Any] = {
        "name": table.ref.parts[-1],
        "databaseSchema": _schema_fqn(table),
        "description": table.description,
        "columns": [_column_body(snapshot, table, column) for column in table.columns],
        # REQ-1385: OpenMetadata renders sourceUrl as the asset's outbound link — the
        # dereference path back to the governed definition.
        "sourceUrl": table.semantic_uri,
    }
    if table.aliases:
        body["displayName"] = table.aliases[0]
    tag_fqns = _governance_tag_fqns(snapshot, table.ref.fqn())
    if tag_fqns:
        body["tags"] = [_tag_label(fqn) for fqn in tag_fqns]
    if table.domain_id:
        # OpenMetadata 1.8+: an entity names its domains as a list.
        body["domains"] = [table.domain_id]
    edges = [edge for edge in snapshot.relationships if edge.source.fqn() == table.ref.fqn()]
    if edges:
        body["extension"] = {
            RELATIONSHIP_PROPERTY: json.dumps(
                [
                    {
                        "id": edge.id,
                        "uri": edge.semantic_uri,  # REQ-1385
                        **previous_uris_payload(edge),  # REQ-2294
                        "target": edge.target.fqn() if edge.target is not None else None,
                        "sourceColumn": edge.source_column,
                        "targetColumn": edge.target_column,
                        "cardinality": edge.cardinality,
                        "owner": edge.owner.id if edge.owner is not None else None,
                        "version": edge.version,
                        "needsReview": edge.needs_review,
                        # REQ-1586: kind plus, on a junction-backed edge, the associative table it traverses.
                        **junction_payload(edge),
                    }
                    for edge in edges
                ]
            )
        }
    rules = snapshot.rules_of(table)
    if rules is not None:  # REQ-2375
        body.setdefault("extension", {})[RECORD_RULES_PROPERTY] = json.dumps(rules.as_document())
    if snapshot.environment is not None:  # REQ-2261
        body.setdefault("extension", {}).update(
            {
                ENVIRONMENT_PROPERTY: snapshot.environment.name,
                STAGE_PROPERTY: snapshot.environment.stage,
            }
        )
    if table.previous_uris:  # REQ-2294
        body.setdefault("extension", {})[PREVIOUS_URIS_PROPERTY] = json.dumps(
            list(table.previous_uris)
        )
    return Entity(asset=table.ref, path="/api/v1/tables", kind="table", body=body)


def _data_contract_entities(snapshot: MetadataSnapshot) -> list[Entity]:
    """Each data product member's ODCS 3.1 contract, through OpenMetadata's ODCS import
    (REQ-2118): the contract the product's default offer gives on it (REQ-2180), the same document
    Provisa serves at /data-products/{id}/offers/default/contracts/. OpenMetadata holds one
    contract per entity, so a member is published under the offer every product starts with; a
    member that offer gives no contract on (a checker table, or a product whose owner removed it)
    has none published."""
    from provisa.api.metadata_export.odps import offer_contract
    from provisa.core.models import DEFAULT_OFFER

    by_fqn = {table.ref.fqn(): table for table in snapshot.tables}
    entities = []
    for product in snapshot.data_products:
        default = next(
            (o for o in snapshot.offers.get(product.id, ()) if o.name == DEFAULT_OFFER.name), None
        )
        if default is None:
            continue
        for member in product.members:
            table = by_fqn[member.fqn()]
            if member.fqn() not in default.contracts:
                continue
            entities.append(
                Entity(
                    asset=table.ref,
                    path="/api/v1/dataContracts/odcs",
                    kind="data_contract",
                    body=_for_openmetadata(offer_contract(snapshot, product, table, default)),
                    for_table=_table_fqn(table),
                )
            )
    return entities


def _for_openmetadata(contract: dict[str, Any]) -> dict[str, Any]:
    """The ODCS contract in the forms OpenMetadata's import reads.

    ``team``: OpenMetadata reads a member array (ODCS 3.0's form, which 3.1 keeps deprecated) and
    unwraps a 3.1 Team object only to its ``members``, so the members go as that array, each by its
    address with its role; a team whose roles have no holders has no member to send. ``latency``: OpenMetadata's units are minute, hour and day, so a latency
    in seconds is stated in whole minutes, rounded up: still an upper bound on how far a read trails.
    ``customProperties``: OpenMetadata's model reads them as an object of name to value on a schema
    element, a quality rule, a role and a server, where ODCS 3.1 writes a list of
    ``{property, value}`` at every level, so each of those goes as that object
    (:func:`_custom_properties_object`); the contract's own stays a list, each value typed a
    string there, so a list or object value goes as its JSON (:func:`_custom_property_as_text`).
    """
    out = dict(contract)
    if "team" in out:
        team = out.pop("team")
        if "members" in team:
            out["team"] = team["members"]
    if "slaProperties" in out:
        out["slaProperties"] = [_latency_in_minutes(p) for p in out["slaProperties"]]
    if "customProperties" in out:
        out["customProperties"] = [_custom_property_as_text(p) for p in out["customProperties"]]
    if "schema" in out:
        out["schema"] = [_schema_element(e) for e in out["schema"]]
    for key in ("quality", "roles", "servers"):
        if key in out:
            out[key] = [_with_custom_object(e) for e in out[key]]
    return out


def _custom_property_as_text(prop: dict[str, Any]) -> dict[str, Any]:
    """A contract-level custom property as OpenMetadata types it: its value a string. A list or
    object goes as its JSON; a scalar as it is, which OpenMetadata's import reads as text."""
    value = prop["value"]
    if isinstance(value, list | dict):
        return {**prop, "value": json.dumps(value)}
    return prop


def _custom_properties_object(props: list[dict[str, Any]]) -> dict[str, Any]:
    """ODCS's ``[{property, value}]`` as OpenMetadata's ``{property: value}``. Each name is one
    property of its element, so a name given twice is a contract no object can carry."""
    out: dict[str, Any] = {}
    for prop in props:
        name = prop["property"]
        if name in out:
            raise ValueError(f"custom property {name!r} is given twice")
        out[name] = prop["value"]
    return out


def _with_custom_object(element: dict[str, Any]) -> dict[str, Any]:
    if "customProperties" not in element:
        return element
    return {**element, "customProperties": _custom_properties_object(element["customProperties"])}


def _schema_element(element: dict[str, Any]) -> dict[str, Any]:
    """A schema object or property, and those nested in it, with their own and their quality
    rules' custom properties as OpenMetadata reads them."""
    out = _with_custom_object(element)
    if "properties" in out:
        out = {**out, "properties": [_schema_element(p) for p in out["properties"]]}
    if "items" in out:
        out = {**out, "items": _schema_element(out["items"])}
    if "quality" in out:
        out = {**out, "quality": [_with_custom_object(q) for q in out["quality"]]}
    return out


def _latency_in_minutes(prop: dict[str, Any]) -> dict[str, Any]:
    if prop["property"] != "latency":
        return prop
    minutes = -(-prop["value"] // 60)
    for unit, size in (("day", 1440), ("hour", 60)):
        if minutes % size == 0:
            return {**prop, "value": minutes // size, "unit": unit}
    return {**prop, "value": minutes, "unit": "minute"}


def _data_product_entity(product: DataProductAsset) -> Entity:
    """A published DataProductAsset as OpenMetadata's own DataProducts construct (REQ-1634).

    ``members`` names member tables by fullyQualifiedName; ``publish`` attaches each by the
    server-assigned id its table upsert returned, the same resolve-by-id pattern the lineage
    requests use.
    """
    body: dict[str, Any] = {
        "name": product.id,
        "domains": [product.domain_id],
        # REQ-2118: OpenMetadata's data product has a description and no field for the rest of
        # the ODPS fields, so they follow the purpose in it.
        "description": product.described(),
    }
    if product.name and product.name != product.id:
        body["displayName"] = product.name
    return Entity(
        asset=product.ref,
        path="/api/v1/dataProducts",
        kind="data_product",
        body=body,
        owned_by=product.owner.id if product.owner is not None else None,
        # A member by OpenMetadata's own FQN (service.database.schema.table), the key its table
        # upsert returns and table_ids holds; Provisa's source.schema.table matches no table.
        members=tuple(_member_fqn(ref) for ref in product.members),
    )


# REQ-1443: Provisa's scan outcomes in OpenMetadata's own vocabulary. A warn maps to Failed, not
# Success — the checker raised it because a threshold was breached, and the severity is the
# author's volume knob, not a verdict. error/skipped/never_run are absent on purpose: they reached
# no verdict, and OpenMetadata's Aborted would claim a run that did not reach one here.
_TEST_CASE_STATUSES: dict[str, str] = {"pass": "Success", "fail": "Failed", "warn": "Failed"}


def _test_definition_name(assertion: DataQualityAssertion, entity_type: str) -> str:
    """The TestDefinition a check publishes under (REQ-1443).

    Keyed by checker, check type and entity type together: OpenMetadata's own definitions
    (``columnValuesToBeNotNull`` and the rest) describe tests OpenMetadata runs, and reusing one
    would say the catalog executes a check the checker actually executes elsewhere. A definition
    is COLUMN- or TABLE-scoped in OpenMetadata, so a check type used at both levels needs one of
    each rather than a single definition that lies about half its uses.
    """
    return f"provisa_{assertion.checker}_{assertion.check_type}_{entity_type.lower()}"


def _entity_type_of(assertion: DataQualityAssertion, table: TableAsset) -> str:
    """``COLUMN`` when the assertion's ref carries a column beyond the table's parts."""
    return "COLUMN" if len(assertion.asset.parts) > len(table.ref.parts) else "TABLE"


def _test_suite_name(table: TableAsset) -> str:
    return f"{_table_fqn(table)}.testSuite"


def _entity_link(assertion: DataQualityAssertion, table: TableAsset) -> str:
    table_link = f"<#E::table::{_table_fqn(table)}"
    if _entity_type_of(assertion, table) == "COLUMN":
        return f"{table_link}::columns::{assertion.asset.parts[-1]}>"
    return f"{table_link}>"


def _data_quality_entities(snapshot: MetadataSnapshot) -> list[Entity]:
    """Contract checks as OpenMetadata TestDefinitions, basic TestSuites and TestCases.

    Published on the OBSERVED table — the one the checker scans — because that is where a
    consumer asks whether a column is checked. The results table publishes as an ordinary
    table alongside; the link back to it rides each test case's description, since
    ``CreateTestCase`` carries no field for a second asset reference.

    Order is the contract, as it is for classifications: a test case names a definition and a
    suite by FQN, and OpenMetadata rejects a reference it cannot resolve. A basic suite (one
    bound to a single table) rather than a logical one, because a logical suite takes its
    members through a separate endpoint while a basic suite owns the tests on its table.

    ``testPlatforms`` names the checker itself — OpenMetadata's enum already has ``Soda`` and
    ``GreatExpectations`` — so the catalog reports which engine runs the test rather than
    implying OpenMetadata does.
    """
    tables = {table.ref.fqn(): table for table in snapshot.tables}
    definitions: dict[str, Entity] = {}
    suites: dict[str, Entity] = {}
    cases: list[Entity] = []
    results: list[Entity] = []
    for assertion in snapshot.assertions:
        # The observed table is a published table by construction: the builder emits an
        # assertion only when both ends survive the Data Product filter.
        table = tables[".".join(assertion.asset.parts[:3])]
        entity_type = _entity_type_of(assertion, table)
        definition_name = _test_definition_name(assertion, entity_type)
        platform = _TEST_PLATFORMS[assertion.checker]
        definitions.setdefault(
            definition_name,
            Entity(
                asset=AssetRefStub(definition_name),
                path="/api/v1/dataQuality/testDefinitions",
                kind="test_definition",
                body={
                    "name": definition_name,
                    "displayName": f"{platform} {assertion.check_type}",
                    "description": (
                        f"A {assertion.check_type} check {platform} runs against Provisa. "
                        "The check's own text is on each test case."
                    ),
                    "entityType": entity_type,
                    "testPlatforms": [platform],
                    "parameterDefinition": [],
                },
            ),
        )
        suite_name = _test_suite_name(table)
        suites.setdefault(
            suite_name,
            Entity(
                asset=table.ref,
                path="/api/v1/dataQuality/testSuites/basic",
                kind="test_suite",
                body={
                    "name": suite_name,
                    "description": f"Data-quality contract Provisa registered over {table.ref.fqn()}.",
                    "basicEntityReference": _table_fqn(table),
                },
            ),
        )
        cases.append(
            Entity(
                asset=assertion.asset,
                path="/api/v1/dataQuality/testCases",
                kind="test_case",
                body={
                    "name": _test_case_name(assertion, table),
                    "entityLink": _entity_link(assertion, table),
                    "testDefinition": definition_name,
                    "description": _test_case_description(assertion),
                    "parameterValues": [],
                },
            )
        )
        # REQ-1443: the last scan's verdict, on OpenMetadata's own test-result endpoint, so the
        # catalog's Data Quality tab shows the current state rather than only the test's
        # existence. A check that reached no verdict — never run, errored, skipped — posts no
        # result: OpenMetadata's own statuses are outcomes, and Aborted would claim a run that
        # either never happened or is still the checker's business to report.
        result_body = _test_case_result(assertion)
        if result_body is not None:
            case_fqn = _test_case_fqn(assertion, table)
            results.append(
                Entity(
                    asset=assertion.asset,
                    # OpenMetadata 2.0: a result is posted to the results resource, by case FQN.
                    path=f"/api/v1/dataQuality/testCases/testCaseResults/{case_fqn}",
                    kind="test_case_result",
                    body=result_body,
                    method="POST",
                )
            )
    # Results last: a result addresses its test case by FQN, and OpenMetadata rejects one it
    # cannot resolve — the same ordering contract the cases have with their definitions.
    return [*definitions.values(), *suites.values(), *cases, *results]


def _test_case_fqn(assertion: DataQualityAssertion, table: TableAsset) -> str:
    """How OpenMetadata addresses a test case: its entity's FQN, then the case name."""
    name = _test_case_name(assertion, table)
    if _entity_type_of(assertion, table) == "COLUMN":
        return f"{_column_fqn(table, assertion.asset.parts[-1])}.{name}"
    return f"{_table_fqn(table)}.{name}"


def _test_case_description(assertion: DataQualityAssertion) -> str:
    """The test case's description: the check's text, severity and where its outcomes land.

    REQ-392: an unreadable results table is stated here with the refusal. OpenMetadata's result
    statuses (Success, Failed, Aborted, Queued) each describe a run, and a result needs the run's
    timestamp; an unreadable table names no run, so the test case's own text is the closest place
    OpenMetadata has for it.
    """
    text = (
        f"{assertion.definition}\n\n"
        f"Severity: {assertion.severity}. "
        f"Outcomes land in {assertion.results_table.fqn()}."
    )
    outcome = assertion.outcome
    if outcome.status == DataQualityOutcome.UNREADABLE:
        text += f"\n\nLast outcome: {outcome.status} ({outcome.reason})."
    return text


def _test_case_result(assertion: DataQualityAssertion) -> dict[str, Any] | None:
    """One check's last verdict as a ``CreateTestCaseResult``, or None when it reached none.

    ``timestamp`` is epoch milliseconds, which is how OpenMetadata timestamps every result, and
    it is the scan's own time rather than the publish time — a result stamped now would claim the
    check was verified by this export.
    """
    outcome = assertion.outcome
    status = _TEST_CASE_STATUSES.get(outcome.status)
    if status is None:
        return None
    assert outcome.scan_time is not None  # a verdict implies the scan that reached it
    result_text = f"{assertion.checker} reported {outcome.status} (severity {assertion.severity})"
    if outcome.failed_rows is not None:
        result_text += f"; {outcome.failed_rows} failing rows"
    return {
        "timestamp": int(outcome.scan_time.timestamp() * 1000),
        "testCaseStatus": status,
        "result": result_text,
        "testResultValue": (
            [{"name": assertion.check_type, "value": str(outcome.metric_value)}]
            if outcome.metric_value is not None
            else []
        ),
    }


def _test_case_name(assertion: DataQualityAssertion, table: TableAsset) -> str:
    """A per-suite unique name, derived from what the check is about rather than its position.

    An index would renumber every case below a check the steward removed from the contract, so
    the next publish would address a different test case with each name.
    """
    scope = (
        assertion.asset.parts[-1]
        if _entity_type_of(assertion, table) == "COLUMN"
        else table.ref.parts[-1]
    )
    digest = sha256(
        "|".join([assertion.checker, assertion.check_type, scope, assertion.definition]).encode()
    ).hexdigest()[:12]
    return f"provisa_{assertion.check_type}_{scope}_{digest}"


# REQ-1953: a column profile's measures by OpenMetadata's ColumnProfile field names.
_COLUMN_PROFILE_FIELDS: tuple[tuple[str, str], ...] = (
    ("row_count", "valuesCount"),
    ("null_count", "nullCount"),
    ("null_share", "nullProportion"),
    ("distinct_count", "distinctCount"),
    ("distinct_ratio", "distinctProportion"),
    ("min_value", "min"),
    ("max_value", "max"),
    ("mean", "mean"),
    ("stddev", "stddev"),
    ("variance", "variance"),
)


def _table_profile_body(profile: "TableProfile") -> dict[str, Any]:
    """A member's latest profile as a ``CreateTableProfile``: the table's row and column counts and
    each published column's measures. ``timestamp`` is the run's own time in epoch milliseconds,
    so a republish restates that run rather than claiming a new one; a measure the profile does
    not show the catalog's role is left out, not sent as a value."""
    timestamp = int(profile.run_time.timestamp() * 1000)
    table: dict[str, Any] = {"timestamp": timestamp, "columnCount": len(profile.columns)}
    if profile.row_count is not None:
        table["rowCount"] = profile.row_count
    columns = []
    for column in profile.columns:
        body: dict[str, Any] = {"name": column.name, "timestamp": timestamp}
        for field_name, om_name in _COLUMN_PROFILE_FIELDS:
            value = getattr(column, field_name)
            if value is not None:
                body[om_name] = value
        columns.append(body)
    return {"tableProfile": table, "columnProfile": columns}


def _table_profile_entities(snapshot: MetadataSnapshot) -> list[Entity]:
    """REQ-1953: each product member's latest profile, on OpenMetadata's own table-profile
    resource, where its Profiler tab reads table and column profiles. Addressed by the table's
    server-assigned id, which only the table's own upsert returns."""
    tables = {table.ref.fqn(): table for table in snapshot.tables}
    return [
        Entity(
            asset=profile.table,
            path="/api/v1/tables/{id}/tableProfile",
            kind="table_profile",
            body=_table_profile_body(profile),
            for_table=_table_fqn(tables[profile.table.fqn()]),
        )
        for profile in snapshot.profiles
    ]


def to_entities(snapshot: MetadataSnapshot) -> list[Entity]:
    """The snapshot as OpenMetadata upserts, in dependency order.

    Classifications and tags, then services, databases and schemas, then domains, then tables.
    Each level references the one before it by FQN, and OpenMetadata rejects a reference it
    cannot resolve — so the order is the contract, not a preference.
    """
    entities: list[Entity] = _classification_entities(snapshot)

    # A schema names its database and a database its service, so a view is seated in the derived
    # layer's service.
    for source in snapshot.container_sources():
        entities.extend(_service_and_database(source.ref, source.id, source.description))

    for schema_fqn, table in {_schema_fqn(t): t for t in snapshot.tables}.items():
        entities.append(
            Entity(
                asset=table.ref,
                path="/api/v1/databaseSchemas",
                kind="schema",
                body={
                    "name": schema_fqn.rsplit(".", 1)[-1],
                    "database": _database_fqn(table.ref.parts[0]),
                },
            )
        )

    # Stewards and data-product owners become OpenMetadata users before the domains/products
    # that name them: an owner is an entity reference the server resolves by UUID, so naming a
    # user the catalog has never heard of is rejected outright.
    owner_ids = {d.steward.id for d in snapshot.domains if d.steward is not None}
    owner_ids |= {p.owner.id for p in snapshot.data_products if p.owner is not None}  # REQ-1634
    for steward_id in sorted(owner_ids):
        entities.append(
            Entity(
                asset=AssetRefStub(steward_id),
                path="/api/v1/users",
                kind="user",
                body={
                    "name": steward_id,
                    "displayName": steward_id,
                    "email": _steward_email(steward_id),
                },
            )
        )

    for domain in snapshot.domains:
        body: dict[str, Any] = {
            "name": domain.id,
            "domainType": "Aggregate",
            "description": domain.description,
        }
        # REQ-609: an unstewarded domain publishes with no owner and a description that says
        # so. Assigning a placeholder owner would report accountability nobody holds.
        # A retired one is out of service, so its governance is not pending (REQ-1387).
        if domain.steward is None and not domain.retired:
            body["description"] = (
                f"{domain.description}\n\n(No designated steward — governance pending.)"
            )
        entities.append(
            Entity(
                asset=AssetRefStub(domain.id),
                path="/api/v1/domains",
                kind="domain",
                body=body,
                owned_by=domain.steward.id if domain.steward is not None else None,
            )
        )

    entities.extend(_table_entity(snapshot, table) for table in snapshot.tables)
    # REQ-1634: after the tables their members reference, before lineage/dataquality.
    entities.extend(_data_product_entity(product) for product in snapshot.data_products)
    # REQ-2118: each member's ODCS contract, imported onto the member table once it exists.
    entities.extend(_data_contract_entities(snapshot))
    # REQ-1443: after the tables, because a test case's entityLink addresses the table it
    # observes and OpenMetadata resolves that link at creation time.
    entities.extend(_data_quality_entities(snapshot))
    # REQ-1953: after the tables, whose ids address their profiles.
    entities.extend(_table_profile_entities(snapshot))
    return entities


def to_lineage_requests(snapshot: MetadataSnapshot) -> list[Entity]:
    """Column lineage as OpenMetadata ``AddLineage`` requests, one per (upstream, downstream).

    Grouped by table pair: OpenMetadata models the edge between two tables and hangs the
    column pairs off it, so emitting one request per column would overwrite the previous
    column's edge rather than adding to it.

    The two endpoints are named here by ``fullyQualifiedName``. OpenMetadata's ``AddLineage``
    resolves an edge by the entity's UUID, which only the server knows, so :meth:`publish`
    substitutes the id it got back when it upserted that table.
    """
    by_table: dict[tuple[str, str], list[dict[str, list[str] | str]]] = {}
    downstream_by_key: dict[tuple[str, str], AssetRef] = {}
    table_by_prefix = {table.ref.fqn(): table for table in snapshot.tables}

    for edge in snapshot.lineage:
        up_prefix = ".".join(edge.upstream.parts[:-1])
        down_prefix = ".".join(edge.downstream.parts[:-1])
        upstream_table = table_by_prefix[up_prefix]
        downstream_table = table_by_prefix[down_prefix]
        key = (_table_fqn(upstream_table), _table_fqn(downstream_table))
        by_table.setdefault(key, []).append(
            {
                "fromColumns": [_column_fqn(upstream_table, edge.upstream.parts[-1])],
                "toColumn": _column_fqn(downstream_table, edge.downstream.parts[-1]),
                # The transform Provisa resolved from the compiled SQL, which is what makes
                # this lineage explainable rather than a bare dependency claim.
                "function": " | ".join(edge.transforms),
            }
        )
        downstream_by_key[key] = edge.downstream

    return [
        Entity(
            asset=downstream_by_key[(up_fqn, down_fqn)],
            path="/api/v1/lineage",
            kind="lineage",
            body={
                "edge": {
                    "fromEntity": {"fullyQualifiedName": up_fqn, "type": "table"},
                    "toEntity": {"fullyQualifiedName": down_fqn, "type": "table"},
                    "lineageDetails": {"columnsLineage": columns},
                }
            },
        )
        for (up_fqn, down_fqn), columns in by_table.items()
    ]


@dataclass(frozen=True)
class TermPlan:  # REQ-1387
    """One glossary-term upsert: its target FQN, phase-1 body, and deferred relatedTerms."""

    term: GlossaryTermAsset
    fqn: str
    body: dict[str, Any]
    related: tuple[str, ...]


def to_term_plans(snapshot: MetadataSnapshot) -> tuple[list[TermPlan], list[AssetError]]:
    """The published term graph as OpenMetadata glossary-term upserts, parents first.

    The four edge types map onto OpenMetadata's own constructs (REQ-1387):

    * ``KIND_OF`` becomes the glossary's parent-child hierarchy — the native "is a kind
      of" construct. The tree holds one parent, so a term asserting several keeps the
      lowest-id target as its tree position and the rest publish as ``relatedTerms``,
      dropping no asserted edge.
    * ``SYNONYM_OF`` becomes ``synonyms`` — OpenMetadata models a synonym as an
      alternative NAME, not a term link, so the target term's name is what publishes.
    * ``RELATED_TO``, ``PART_OF``, and the six newer types (``VALID_VALUE_OF``,
      ``DERIVED_FROM``, ``REPLACES``, ``PREFERRED_TERM_FOR``, ``TRANSLATION_OF``,
      ``ANTONYM_OF``) all become ``relatedTerms`` — OpenMetadata's glossary model has no
      construct for enumerations, lineage, deprecation, preference, translation, or
      antonymy at the term-relation level, so the untyped term link is deliberately the
      closest native fit for all of them, the same choice already made for RELATED_TO and
      PART_OF. They are deferred to a second pass because both endpoints must exist first.

    A ``KIND_OF`` cycle cannot be a tree: the term closing the loop publishes at the
    glossary root and the cycle is reported rather than silently rewired.
    """
    by_id = {term.term_id: term for term in snapshot.glossary_terms}
    gname = _glossary_name(snapshot.org_id)
    kind_of: dict[int, list[int]] = {}
    related_ids: dict[int, list[int]] = {}
    synonym_ids: dict[int, list[int]] = {}
    for edge in snapshot.glossary_edges:
        if edge.rel_type == _KIND_OF:
            kind_of.setdefault(edge.from_term_id, []).append(edge.to_term_id)
        elif edge.rel_type == _SYNONYM_OF:
            synonym_ids.setdefault(edge.from_term_id, []).append(edge.to_term_id)
        else:  # RELATED_TO | PART_OF | VALID_VALUE_OF | DERIVED_FROM | REPLACES |
            # PREFERRED_TERM_FOR | TRANSLATION_OF | ANTONYM_OF — all fall to relatedTerms
            related_ids.setdefault(edge.from_term_id, []).append(edge.to_term_id)
    parent: dict[int, int] = {}
    for from_id, targets in kind_of.items():
        ordered = sorted(targets)
        parent[from_id] = ordered[0]
        if ordered[1:]:
            related_ids.setdefault(from_id, []).extend(ordered[1:])
    errors: list[AssetError] = []
    for term_id in sorted(parent):
        seen: set[int] = set()
        cursor = term_id
        while cursor in parent:
            if cursor in seen:
                errors.append(
                    AssetError(
                        asset=AssetRefStub(by_id[cursor].name),
                        message=(
                            f"glossary term {by_id[cursor].name!r}: KIND_OF cycle — "
                            "published at the glossary root instead of nested"
                        ),
                    )
                )
                del parent[cursor]
                break
            seen.add(cursor)
            cursor = parent[cursor]

    # REQ-2141: each top-level term goes beneath its role's group term.
    groups: dict[str, int] = {}
    for group_id, role in enumerate(sorted({t.role for t in snapshot.glossary_terms}), start=1):
        name, definition = ROLE_GROUPS[role]
        groups[role] = -group_id
        by_id[-group_id] = GlossaryTermAsset(
            term_id=-group_id,
            name=name,
            definition=definition,
            is_abstract=True,
            deprecated=False,
            status="approved",
            grounding=NOT_GROUNDED,  # a role group names no data
            semantic_uri=f"{glossary_uri(snapshot.uri_org_id)}/roles/{role}",
        )
    for term in snapshot.glossary_terms:
        if term.term_id not in parent:
            parent[term.term_id] = groups[term.role]

    def _fqn(term_id: int) -> str:
        chain = [by_id[term_id].name]
        cursor = term_id
        while cursor in parent:
            cursor = parent[cursor]
            chain.append(by_id[cursor].name)
        return ".".join([gname, *reversed(chain)])

    def _depth(term_id: int) -> int:
        depth = 0
        cursor = term_id
        while cursor in parent:
            cursor = parent[cursor]
            depth += 1
        return depth

    plans: list[TermPlan] = []
    for term in sorted(by_id.values(), key=lambda t: (_depth(t.term_id), t.term_id)):
        body: dict[str, Any] = {
            "glossary": gname,
            "name": term.name,
            # OpenMetadata requires ``description`` on CreateGlossaryTerm (a schema-required
            # field), so a term with no definition publishes an empty one rather than being
            # withheld — REQ-1387, the vendor schema mandates the value.
            "description": term.definition or "",
        }
        if term.term_id in parent:
            body["parent"] = _fqn(parent[term.term_id])
        if term.term_id > 0:  # a Provisa term, not a role's group term
            body["extension"] = {ROLE_PROPERTY: term.role}
        synonyms = sorted(by_id[target].name for target in synonym_ids.get(term.term_id, []))
        if synonyms:
            body["synonyms"] = synonyms
        plans.append(
            TermPlan(
                term=term,
                fqn=_fqn(term.term_id),
                body=body,
                related=tuple(sorted(_fqn(target) for target in related_ids.get(term.term_id, []))),
            )
        )
    return plans, errors


@register_provider
class OpenMetadataExport(MetadataExport, CatalogReader):  # REQ-1069
    """Publish a snapshot to an OpenMetadata server's ingestion API."""

    binds_products = False  # REQ-1634 STATUS: see MetadataExport.binds_products

    provider_name = "openmetadata"

    # REQ-1389: read-merge the live table before every table PUT. A PUT replaces the fields
    # sent, and stewards tag and enrich the SAME entity inside OpenMetadata — without the
    # merge, every publish clobbers their work. Same gate shape as Atlas's
    # ``classification_merge``: a class attribute, so a test (or an Atlas-shaped subclass)
    # can switch the pass off without touching config.
    tag_merge = True

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        token = self._config.token.get_secret_value() or self._config.api_key.get_secret_value()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _url(self, path: str) -> str:
        return f"{self._config.endpoint.rstrip('/')}{path}"

    @staticmethod
    def _resolve_edge(body: dict[str, Any], table_ids: dict[str, str]) -> str | None:
        """Fill both endpoints' ``id`` in place; return the first FQN that has no id yet."""
        for side in ("fromEntity", "toEntity"):
            ref = body["edge"][side]
            entity_id = table_ids.get(ref["fullyQualifiedName"])
            if entity_id is None:
                return ref["fullyQualifiedName"]
            ref["id"] = entity_id
        return None

    async def _sync_members(
        self, client: httpx.AsyncClient, name: str, member_ids: set[str]
    ) -> str | None:
        """Make the data product ``name``'s assets exactly ``member_ids`` (REQ-1634): the ones it
        lacks added, the ones it holds beyond them removed, through OpenMetadata's bulk asset
        calls. The refusal, or None."""
        listed = await client.get(
            self._url(f"/api/v1/dataProducts/name/{name}/assets"),
            params={"limit": "1000"},
            headers=self._headers(),
        )
        if listed.status_code >= 400:
            return f"its assets: HTTP {listed.status_code}: {listed.text[:300]}"
        held = {a["id"]: a["type"] for a in listed.json().get("data", [])}
        for action, refs in (
            ("add", [{"id": i, "type": "table"} for i in sorted(member_ids - set(held))]),
            (
                "remove",
                [{"id": i, "type": t} for i, t in sorted(held.items()) if i not in member_ids],
            ),
        ):
            if not refs:
                continue
            response = await client.put(
                self._url(f"/api/v1/dataProducts/{name}/assets/{action}"),
                json={"assets": refs},
                headers=self._headers(),
            )
            if response.status_code >= 400 or response.json().get("status") != "success":
                return f"assets/{action}: HTTP {response.status_code}: {response.text[:300]}"
        return None

    async def _register_table_properties(self, client: httpx.AsyncClient, names: set[str]) -> None:
        """Declare the table custom properties the extensions being sent are stored under."""
        for name in sorted(names):
            await self._register_property(client, "table", name, TABLE_PROPERTIES[name])

    async def _register_property(
        self, client: httpx.AsyncClient, entity: str, name: str, description: str
    ) -> None:
        """Declare a string custom property on an entity type.

        OpenMetadata rejects an extension field the entity type does not declare, so the
        property has to exist before the first entity that carries one. Both the type ids are
        the server's, so they are read rather than assumed; the PUT itself is an upsert.
        """
        ids: dict[str, str] = {}
        for type_name, category in ((entity, "entity"), ("string", "field")):
            response = await client.get(
                self._url(f"/api/v1/metadata/types/name/{type_name}"),
                params={"category": category},
                headers=self._headers(),
            )
            response.raise_for_status()
            ids[type_name] = response.json()["id"]
        response = await client.put(
            self._url(f"/api/v1/metadata/types/{ids[entity]}"),
            json={
                "name": name,
                "description": description,
                "propertyType": {"id": ids["string"], "type": "type"},
            },
            headers=self._headers(),
        )
        response.raise_for_status()

    @staticmethod
    def _merged_tags(
        live_tags: list[dict[str, Any]] | None,
        our_tags: list[dict[str, Any]] | None,
        glossary: GlossaryOutcome,
    ) -> list[dict[str, Any]]:
        """Provisa's tags to match the snapshot, everyone else's preserved (REQ-1389).

        Ownership is authorship: a label under ``Provisa.``, or an ``Automated`` assignment of
        a term in Provisa's glossary, was authored here and is added/removed to track the
        snapshot; any other label was applied by a steward inside OpenMetadata and is carried
        through untouched. Where a steward assigned the same term by hand, theirs stands and
        Provisa's is not added beside it.
        """
        steward = [
            tag
            for tag in live_tags or []
            if not str(tag.get("tagFQN", "")).startswith(f"{CLASSIFICATION}.")
            and not glossary.owns(tag)
        ]
        held = {str(tag.get("tagFQN")) for tag in steward}
        ours = [tag for tag in our_tags or [] if tag["tagFQN"] not in held]
        return [*ours, *steward]

    async def _merge_live_table(
        self,
        client: httpx.AsyncClient,
        entity: Entity,
        result: PublishResult,
        glossary: GlossaryOutcome,
    ) -> bool:
        """Overlay the live table's human-owned state onto the outgoing PUT body (REQ-1389);
        whether the table may be written.

        Preserved: steward tag labels at table and column level, extension keys other than
        Provisa's relationship property, and the PUT-body fields the exporter never authors
        (``_CARRIED_TABLE_FIELDS``). Overwritten: everything Provisa authored — description,
        columns, ``Provisa.*`` tags, the relationship extension. A failed read refuses the
        table's write, reported by name: a PUT sent blind would replace the extension a
        steward keeps custom properties in. The publish continues with the other assets.
        """
        fqn = f"{entity.body['databaseSchema']}.{entity.body['name']}"
        try:
            response = await client.get(
                self._url(f"/api/v1/tables/name/{fqn}"),
                params={"fields": "tags,columns,extension,owners"},
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            result.errors.append(
                AssetError(
                    asset=entity.asset,
                    message=(
                        f"table {entity.asset.fqn()}: not written: the live read its "
                        f"steward state is kept from failed ({describe_http_failure(exc)})"
                    ),
                )
            )
            return False
        if response.status_code == 404:
            # First publish of this table: nothing live, nothing human to preserve.
            return True
        if response.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=entity.asset,
                    message=(
                        f"table {entity.asset.fqn()}: not written: the live read its "
                        f"steward state is kept from failed (HTTP {response.status_code})"
                    ),
                )
            )
            return False
        self._overlay_live_table(entity, response.json(), glossary)
        return True

    def _overlay_live_table(
        self, entity: Entity, live: dict[str, Any], glossary: GlossaryOutcome
    ) -> None:
        """Carry one live table's human-owned state onto the outgoing PUT body (REQ-1389)."""
        entity.body["tags"] = self._merged_tags(live.get("tags"), entity.body.get("tags"), glossary)
        live_columns = {c.get("name"): c for c in live.get("columns") or []}
        for column in entity.body["columns"]:
            live_column = live_columns.get(column["name"])
            if live_column is None:
                continue
            column["tags"] = self._merged_tags(
                live_column.get("tags"), column.get("tags"), glossary
            )
        # Extension keys Provisa does not own are somebody's custom properties; Provisa's own
        # (TABLE_PROPERTIES) track the snapshot, including their removal.
        live_extension = {
            k: v for k, v in (live.get("extension") or {}).items() if k not in TABLE_PROPERTIES
        }
        if live_extension:
            entity.body["extension"] = {**live_extension, **entity.body.get("extension", {})}
        for field in _CARRIED_TABLE_FIELDS:
            if field not in entity.body and live.get(field) is not None:
                entity.body[field] = live[field]

    async def _succeed_rebound_table(
        self,
        client: httpx.AsyncClient,
        entity: Entity,
        stored: tuple[str, str],
        new_fqn: str,
        result: PublishResult,
        glossary: GlossaryOutcome,
    ) -> bool:
        """Succession for a physically re-addressed table (REQ-1389); whether the new table may
        be written.

        The stored binding says this Provisa asset was last published under a different FQN.
        PATCH-by-id cannot rename or re-parent a table (see the module docstring for the
        cited OpenMetadata docs and server source), so the old entity — read by its stored
        UUID, immune to the name change — donates its human enrichment to the new entity's
        first publish, and its own description is marked superseded with a pointer to the
        new FQN and the Provisa URN. A failed read of the predecessor refuses the new table's
        write, reported by name: published without the enrichment, the binding would move and
        the next publish would never carry it. A failed superseded-note PATCH is reported; the
        enrichment is already carried, so the table publishes.
        """
        old_id, old_fqn = stored
        uri = entity.body["sourceUrl"]
        try:
            response = await client.get(
                self._url(f"/api/v1/tables/{old_id}"),
                params={"fields": "tags,columns,extension,owners"},
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            result.errors.append(
                AssetError(
                    asset=entity.asset,
                    message=(
                        f"table {entity.asset.fqn()}: not written: the read of its "
                        f"predecessor {old_fqn!r} (id {old_id}), whose steward enrichment it "
                        f"carries, failed ({describe_http_failure(exc)})"
                    ),
                )
            )
            return False
        if response.status_code == 404:
            # The predecessor is gone from the catalog: nothing to carry, nothing to mark.
            return True
        if response.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=entity.asset,
                    message=(
                        f"table {entity.asset.fqn()}: not written: the read of its "
                        f"predecessor {old_fqn!r} (id {old_id}), whose steward enrichment it "
                        f"carries, failed (HTTP {response.status_code})"
                    ),
                )
            )
            return False
        live = response.json()
        self._overlay_live_table(entity, live, glossary)
        note = (
            f"[Superseded by Provisa] This table was physically re-addressed and is now "
            f"published as {new_fqn}. Provisa URI: {uri}."
        )
        patch = [
            {
                "op": "replace" if live.get("description") is not None else "add",
                "path": "/description",
                "value": note,
            }
        ]
        try:
            deprecate = await client.patch(
                self._url(f"/api/v1/tables/{old_id}"),
                content=json.dumps(patch),
                headers={**self._headers(), "Content-Type": "application/json-patch+json"},
            )
        except httpx.HTTPError as exc:
            result.errors.append(
                AssetError(
                    asset=entity.asset,
                    message=(
                        f"table {entity.asset.fqn()}: superseded note on predecessor "
                        f"{old_fqn!r} failed ({describe_http_failure(exc)})"
                    ),
                )
            )
            return True
        if deprecate.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=entity.asset,
                    message=(
                        f"table {entity.asset.fqn()}: superseded note on predecessor "
                        f"{old_fqn!r} failed (HTTP {deprecate.status_code})"
                    ),
                )
            )
        return True

    async def _read_live_term(
        self, client: httpx.AsyncClient, fqn: str, result: PublishResult
    ) -> tuple[bool, dict[str, Any] | None]:
        """Whether the live term could be read, and the term for the enrichment merge -- None
        when it does not exist yet.

        Same single-writer discipline as the table merge (REQ-1389): a PUT replaces the
        fields sent, and reviewers, references and extension on a Provisa term are steward
        work inside OpenMetadata. A failed read is reported and refuses the term's write; the
        other terms publish.
        """
        try:
            response = await client.get(
                self._url(f"/api/v1/glossaryTerms/name/{fqn}"),
                params={"fields": "tags,reviewers,owners,references,style,relatedTerms,extension"},
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(fqn),
                    message=(
                        f"glossary_term {fqn}: not written: the live read its steward "
                        f"curation is kept from failed ({describe_http_failure(exc)})"
                    ),
                )
            )
            return False, None
        if response.status_code == 404:
            # First publish of this term: nothing live, nothing human to preserve.
            return True, None
        if response.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(fqn),
                    message=(
                        f"glossary_term {fqn}: not written: the live read its steward "
                        f"curation is kept from failed (HTTP {response.status_code})"
                    ),
                )
            )
            return False, None
        return True, response.json()

    async def _rebind_term(
        self,
        client: httpx.AsyncClient,
        plan: TermPlan,
        stored: tuple[str, str],
        gname: str,
        term_ids: dict[str, str],
        result: PublishResult,
    ) -> None:
        """PATCH-rebind a re-addressed term to its new name/parent (REQ-1387, REQ-1389).

        The stored binding says this Provisa term was last published under a different
        FQN. Unlike tables, glossary terms allow rename and re-parenting via PATCH
        (``renameAllowed = true`` — see the module note), so the stored UUID is patched to
        the new position and the fqn-keyed PUT that follows lands on the SAME entity,
        enrichment intact — no succession. A failed rebind is reported and the PUT
        proceeds, creating a fresh term; the predecessor is left untouched, because
        publish never deletes.
        """
        old_id, old_fqn = stored
        ops: list[dict[str, Any]] = []
        if old_fqn.rsplit(".", 1)[-1] != plan.term.name:
            ops.append({"op": "replace", "path": "/name", "value": plan.term.name})
        old_parent = old_fqn.rsplit(".", 1)[0]
        new_parent = plan.fqn.rsplit(".", 1)[0]
        if old_parent != new_parent:
            if new_parent == gname:
                ops.append({"op": "remove", "path": "/parent"})
            else:
                parent_id = term_ids.get(new_parent)
                if parent_id is None:
                    result.errors.append(
                        AssetError(
                            asset=AssetRefStub(plan.fqn),
                            message=(
                                f"glossary_term {plan.fqn}: cannot re-parent — parent "
                                f"{new_parent!r} was not upserted"
                            ),
                        )
                    )
                    return
                ops.append(
                    {
                        "op": "add" if old_parent == gname else "replace",
                        "path": "/parent",
                        "value": {"id": parent_id, "type": "glossaryTerm"},
                    }
                )
        if not ops:
            return
        response = await client.patch(
            self._url(f"/api/v1/glossaryTerms/{old_id}"),
            content=json.dumps(ops),
            headers={**self._headers(), "Content-Type": "application/json-patch+json"},
        )
        if response.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(plan.fqn),
                    message=(
                        f"glossary_term {plan.fqn}: rebind of predecessor {old_fqn!r} "
                        f"(id {old_id}) failed (HTTP {response.status_code}); the upsert "
                        "will create a fresh term without its steward curation"
                    ),
                )
            )

    async def _sync_term_status(
        self,
        client: httpx.AsyncClient,
        plan: TermPlan,
        term_id: str,
        live_status: str | None,
        result: PublishResult,
    ) -> None:
        """Project the deprecated flag onto ``entityStatus`` (REQ-1387).

        ``CreateGlossaryTerm`` carries no status field, so the flag lands as a PATCH after
        the upsert. Provisa authors only the Deprecated transition: a deprecated term is
        marked ``Deprecated``, and a term no longer deprecated that the catalog still
        shows as ``Deprecated`` moves to ``Approved``. Any other status is the stewards'
        review workflow and is never touched.
        """
        if plan.term.in_deprecation:
            if live_status == "Deprecated":
                return
            value = "Deprecated"
        else:
            if live_status != "Deprecated":
                return
            value = "Approved"
        ops = [
            {
                "op": "replace" if live_status is not None else "add",
                "path": "/entityStatus",
                "value": value,
            }
        ]
        response = await client.patch(
            self._url(f"/api/v1/glossaryTerms/{term_id}"),
            content=json.dumps(ops),
            headers={**self._headers(), "Content-Type": "application/json-patch+json"},
        )
        if response.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(plan.fqn),
                    message=(
                        f"glossary_term {plan.fqn}: entityStatus {value!r} failed "
                        f"(HTTP {response.status_code})"
                    ),
                )
            )

    async def _publish_glossary(
        self, client: httpx.AsyncClient, snapshot: MetadataSnapshot, result: PublishResult
    ) -> GlossaryOutcome:
        """Publish the term graph into the Provisa-owned glossary (REQ-1387).

        Everything here is scoped to the ``provisa_<org>`` glossary: no other glossary is
        read, written, or deleted, and a term's absence from the snapshot never deletes it.
        The outcome tells the table pass which terms it may assign (REQ-1389): it runs first,
        because OpenMetadata refuses a label naming a term that does not exist.
        """
        gname = _glossary_name(snapshot.org_id)
        outcome = GlossaryOutcome(glossary=gname)
        if not snapshot.glossary_terms:
            # No term publishes, so every assignment Provisa made is withdrawn.
            outcome.ok = True
            return outcome
        response = await client.put(
            self._url("/api/v1/glossaries"),
            json={
                "name": gname,
                "displayName": GLOSSARY_DISPLAY_NAME,
                "description": (
                    "Business vocabulary Provisa publishes from its governed semantic layer."
                ),
            },
            headers=self._headers(),
        )
        if response.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(gname),
                    message=(
                        f"glossary {gname}: HTTP {response.status_code}: "
                        f"{response.text[:500]}. No terms were published."
                    ),
                )
            )
            return outcome
        outcome.ok = True
        result.published["glossary"] = result.published.get("glossary", 0) + 1
        plans, plan_errors = to_term_plans(snapshot)
        result.errors.extend(plan_errors)
        try:
            # REQ-2141: the role rides a custom property, declared before the first term.
            await self._register_property(
                client,
                "glossaryTerm",
                ROLE_PROPERTY,
                "The term's role in the ontology: class, property or concept.",
            )
        except httpx.HTTPError as exc:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(ROLE_PROPERTY),
                    message=(
                        f"the term role was not exported: declaring the custom property "
                        f"{ROLE_PROPERTY} on the glossaryTerm type failed ({describe_http_failure(exc)}). The terms "
                        "were published without it."
                    ),
                )
            )
            for plan in plans:
                plan.body.pop("extension", None)
        # fqn -> server-assigned UUID and live entity, harvested in the first pass and
        # consumed by rebinds and the relatedTerms pass.
        term_ids: dict[str, str] = {}
        live_by_fqn: dict[str, dict[str, Any]] = {}
        for plan in plans:
            stored = self._bindings.get(plan.term.semantic_uri)
            if stored is not None and stored[1] != plan.fqn:
                await self._rebind_term(client, plan, stored, gname, term_ids, result)
            read, live = await self._read_live_term(client, plan.fqn, result)
            if not read:
                outcome.failed.add(plan.fqn)
                continue
            if live is not None:
                live_by_fqn[plan.fqn] = live
                for field in _CARRIED_TERM_FIELDS:
                    if live.get(field) is not None:
                        # The role is Provisa's own key in the extension; the rest stand.
                        ours = plan.body.get(field) if field == "extension" else None
                        plan.body[field] = {**live[field], **ours} if ours else live[field]
            # relatedTerms a steward linked OUTSIDE the Provisa glossary are theirs and
            # ride through; inside it, the snapshot's edges are the source of truth and
            # land in the second pass.
            foreign_related = [
                ref["fullyQualifiedName"]
                for ref in (live or {}).get("relatedTerms") or []
                if not str(ref["fullyQualifiedName"]).startswith(f"{gname}.")
            ]
            if foreign_related:
                plan.body["relatedTerms"] = foreign_related
            response = await client.put(
                self._url("/api/v1/glossaryTerms"), json=plan.body, headers=self._headers()
            )
            if response.status_code >= 400:
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(plan.fqn),
                        message=(
                            f"glossary_term {plan.fqn}: HTTP {response.status_code}: "
                            f"{response.text[:500]}"
                        ),
                    )
                )
                outcome.failed.add(plan.fqn)
                continue
            body = response.json()
            term_ids[plan.fqn] = body["id"]
            if plan.term.term_id < 0:
                # REQ-2141: a role's group term -- Provisa's structure, not a Provisa term.
                result.published["glossary_group"] = result.published.get("glossary_group", 0) + 1
                continue
            outcome.term_fqns[plan.term.term_id] = body["fullyQualifiedName"]
            # REQ-1389: capture the vendor's own id for this term, keyed by the canonical
            # Provisa URN, so the next publish can rebind by identity.
            result.bindings[plan.term.semantic_uri] = (body["id"], body["fullyQualifiedName"])
            result.published["glossary_term"] = result.published.get("glossary_term", 0) + 1
            await self._sync_term_status(
                client, plan, body["id"], (live or {}).get("entityStatus"), result
            )
        # Second pass: relatedTerms, once every endpoint exists — OpenMetadata rejects a
        # reference it cannot resolve, and the edges can be cyclic.
        for plan in plans:
            if not plan.related or plan.fqn not in term_ids:
                continue
            targets = [fqn for fqn in plan.related if fqn in term_ids]
            for missing in (fqn for fqn in plan.related if fqn not in term_ids):
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(plan.fqn),
                        message=(
                            f"glossary_term {plan.fqn}: related term {missing!r} was not "
                            "upserted, so the edge cannot be addressed"
                        ),
                    )
                )
            if not targets:
                continue
            body = {
                **plan.body,
                "relatedTerms": [*plan.body.get("relatedTerms", []), *targets],
            }
            response = await client.put(
                self._url("/api/v1/glossaryTerms"), json=body, headers=self._headers()
            )
            if response.status_code >= 400:
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(plan.fqn),
                        message=(
                            f"glossary_term {plan.fqn}: relatedTerms HTTP "
                            f"{response.status_code}: {response.text[:500]}"
                        ),
                    )
                )
        return outcome

    async def publish(self, snapshot: MetadataSnapshot) -> PublishResult:
        result = PublishResult(provider_name=self.provider_name)
        requests = [*to_entities(snapshot), *to_lineage_requests(snapshot)]
        # fullyQualifiedName -> server-assigned UUID, harvested from the table upserts and
        # consumed by the lineage requests that follow them.
        table_ids: dict[str, str] = {}
        # Provisa URI (each table entity's sourceUrl) -> the table, whose columns are bound.
        tables_by_uri = {table.semantic_uri: table for table in snapshot.tables}
        # steward id -> server-assigned UUID, harvested from the user upserts and consumed by
        # the domains they steward.
        user_ids: dict[str, str] = {}
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, event_hooks=sandbox_egress.endpoint_event_hooks()
        ) as client:
            # REQ-1387: business-glossary terms, scoped to the Provisa-owned glossary -- first,
            # so the tables can carry Provisa's term assignments (REQ-1389).
            glossary = await self._publish_glossary(client, snapshot, result)
            _assign_terms(snapshot, requests, glossary)
            table_properties = {
                name
                for entity in requests
                if entity.kind == "table"
                for name in entity.body.get("extension", {})
            }
            if table_properties:
                try:
                    await self._register_table_properties(client, table_properties)
                except httpx.HTTPError as exc:
                    # The extension cannot be published without its properties, but the tables
                    # it hangs off can. Sending the extension anyway would fail every one of
                    # those tables over an obstacle that only affects the extension payload,
                    # so the extension is dropped and the loss is reported here — once, naming
                    # the properties and the reason, rather than once per table.
                    names = ", ".join(sorted(table_properties))
                    result.errors.append(
                        AssetError(
                            asset=AssetRefStub(RELATIONSHIP_PROPERTY),
                            message=(
                                f"custom property {names}: {describe_http_failure(exc)}. Approved "
                                "relationships, environment, stage, earlier URIs and record rules "
                                "were not published; every other asset was."
                            ),
                        )
                    )
                    for entity in requests:
                        entity.body.pop("extension", None)
            for entity in requests:
                if entity.owned_by is not None:
                    owner_id = user_ids.get(entity.owned_by)
                    if owner_id is None:
                        # REQ-609: the steward's user upsert failed, and its own error is
                        # already in the result. Publishing the domain anyway would report it
                        # as unstewarded, which is a governance claim rather than a gap.
                        result.errors.append(
                            AssetError(
                                asset=entity.asset,
                                message=(
                                    f"{entity.kind} {entity.asset.fqn()}: steward "
                                    f"{entity.owned_by!r} was not upserted, so ownership "
                                    "cannot be published"
                                ),
                            )
                        )
                        continue
                    entity.body["owners"] = [{"id": owner_id, "type": "user"}]
                if entity.kind == "lineage":
                    unresolved = self._resolve_edge(entity.body, table_ids)
                    if unresolved is not None:
                        # The table upsert this edge depends on failed, and its own error is
                        # already in the result. Sending the edge anyway would add a second,
                        # misleading failure about lineage rather than about the table.
                        result.errors.append(
                            AssetError(
                                asset=entity.asset,
                                message=(
                                    f"lineage {entity.asset.fqn()}: endpoint {unresolved!r} "
                                    "was not upserted, so the edge cannot be addressed"
                                ),
                            )
                        )
                        continue
                if entity.kind == "data_product":
                    unresolved = next((f for f in entity.members if f not in table_ids), None)
                    if unresolved is not None:
                        # REQ-1634: same failure shape as lineage — the member table's own
                        # upsert error is already reported, so this is a distinct, narrower
                        # failure about the product's membership rather than the table.
                        result.errors.append(
                            AssetError(
                                asset=entity.asset,
                                message=(
                                    f"data_product {entity.asset.fqn()}: member {unresolved!r} "
                                    "was not upserted, so it cannot be addressed"
                                ),
                            )
                        )
                        continue
                if entity.kind == "table":
                    fqn = f"{entity.body['databaseSchema']}.{entity.body['name']}"
                    stored = self._bindings.get(entity.body["sourceUrl"])
                    if stored is not None and stored[1] != fqn:
                        # REQ-1389: the stored binding says the physical FQN changed —
                        # succession by stored UUID, since PATCH cannot rename a table.
                        if not await self._succeed_rebound_table(
                            client, entity, stored, fqn, result, glossary
                        ):
                            continue
                    if self.tag_merge:
                        # REQ-1389: a PUT replaces the fields sent, so the live entity's
                        # human-owned state is read and carried through first.
                        if not await self._merge_live_table(client, entity, result, glossary):
                            continue
                params: dict[str, str] = {}
                path = entity.path
                if entity.for_table is not None:
                    table_id = table_ids.get(entity.for_table)
                    if table_id is None:
                        # The member table's own upsert failed and is already reported.
                        result.errors.append(
                            AssetError(
                                asset=entity.asset,
                                message=(
                                    f"{entity.kind} {entity.asset.fqn()}: table "
                                    f"{entity.for_table!r} was not upserted, so the "
                                    f"{entity.kind} has nothing to attach to"
                                ),
                            )
                        )
                        continue
                    if entity.kind == "table_profile":
                        # REQ-1953: a profile is a resource of the table, by its id.
                        path = entity.path.format(id=table_id)
                    else:
                        # REQ-2118: replace, so the contract is exactly the one Provisa serves.
                        params = {"entityId": table_id, "entityType": "table", "mode": "replace"}
                if entity.method == "POST":
                    response = await client.post(
                        self._url(path), json=entity.body, headers=self._headers()
                    )
                elif params:
                    response = await client.put(
                        self._url(path),
                        json=entity.body,
                        headers=self._headers(),
                        params=params,
                    )
                else:
                    response = await client.put(
                        self._url(path), json=entity.body, headers=self._headers()
                    )
                if entity.kind == "table" and response.status_code < 400:
                    body = response.json()
                    table_ids[body["fullyQualifiedName"]] = body["id"]
                    # REQ-1389: capture the vendor's own id for this asset, keyed by the
                    # canonical Provisa URN, so the next publish can rebind by identity.
                    result.bindings[entity.body["sourceUrl"]] = (
                        body["id"],
                        body["fullyQualifiedName"],
                    )
                    # REQ-194: each column under its own fullyQualifiedName (the table's and
                    # its name), which is how OpenMetadata addresses a column.
                    for column in tables_by_uri[entity.body["sourceUrl"]].columns:
                        column_fqn = f"{body['fullyQualifiedName']}.{column.name}"
                        result.bindings[column.semantic_uri] = (column_fqn, column_fqn)
                if entity.kind == "user" and response.status_code < 400:
                    user_ids[entity.body["name"]] = response.json()["id"]
                if entity.kind == "data_product" and response.status_code < 400:
                    refused = await self._sync_members(
                        client, entity.body["name"], {table_ids[f] for f in entity.members}
                    )
                    if refused is not None:
                        result.errors.append(
                            AssetError(
                                asset=entity.asset,
                                message=f"data_product {entity.asset.fqn()}: {refused}",
                            )
                        )
                        continue
                if response.status_code >= 400:
                    result.errors.append(
                        AssetError(
                            asset=entity.asset,
                            message=(
                                f"{entity.kind} {entity.asset.fqn()}: "
                                f"HTTP {response.status_code}: {response.text[:500]}"
                            ),
                        )
                    )
                    continue
                result.published[entity.kind] = result.published.get(entity.kind, 0) + 1
        return result

    async def _read_live(
        self, client: httpx.AsyncClient, path: str, fields: str
    ) -> dict[str, Any] | None:
        """One live entity by its name, None when the catalog does not hold it. Any other
        refusal raises, naming the request and the answer (REQ-2247: never an empty read)."""
        response = await client.get(
            self._url(path), params={"fields": fields} if fields else None, headers=self._headers()
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    async def read(self, snapshot: MetadataSnapshot) -> dict[sv.Key, sv.SyncValue]:
        """The catalog's description, column descriptions, owners, tags and glossary links of
        each snapshot table, and the definition of each Provisa term (REQ-2247).

        A glossary label on a term Provisa published reads as that term's name, which is how
        Provisa names it; any other label keeps its OpenMetadata FQN. Tags under the ``Provisa``
        classification are governance Provisa enforces and are not read.
        """
        plans, _ = to_term_plans(snapshot)
        terms = [plan for plan in plans if plan.term.term_id > 0]  # not a role's group term
        term_names = {plan.fqn: plan.term.name for plan in terms}
        values: list[sv.SyncValue] = []
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, event_hooks=sandbox_egress.endpoint_event_hooks()
        ) as client:
            for table in snapshot.tables:
                live = await self._read_live(
                    client, f"/api/v1/tables/name/{_table_fqn(table)}", "tags,columns,owners"
                )
                if live is not None:
                    values += _live_table_values(table, live, term_names)
            for plan in terms:
                live = await self._read_live(client, f"/api/v1/glossaryTerms/name/{plan.fqn}", "")
                if live is not None:
                    name = plan.term.name
                    values.append(
                        sv.SyncValue(sv.TERM_DEFINITION, name, name, _live_description(live))
                    )
        return {v.key: v for v in values}

    async def health(self) -> None:
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, event_hooks=sandbox_egress.endpoint_event_hooks()
        ) as client:
            response = await client.get(
                self._url("/api/v1/system/version"), headers=self._headers()
            )
        response.raise_for_status()

    #: Terms read per page of the glossary listing (REQ-2247).
    glossary_page_size = 100

    async def list_glossary(self) -> list[CatalogTerm]:  # REQ-2247
        """Every glossary term of every glossary on the server, following the ``paging.after``
        cursor to the last page. A term's broader term is its parent term."""
        terms: list[CatalogTerm] = []
        params: dict[str, str | int] = {"limit": self.glossary_page_size, "fields": "parent"}
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, event_hooks=sandbox_egress.endpoint_event_hooks()
        ) as client:
            while True:
                response = await client.get(
                    self._url("/api/v1/glossaryTerms"), params=params, headers=self._headers()
                )
                response.raise_for_status()
                page = response.json()
                for row in page["data"]:
                    parent = row.get("parent")
                    terms.append(
                        CatalogTerm(
                            name=row["name"],
                            definition=(row.get("description") or "").strip() or None,
                            broader=(BroaderTerm(parent["name"], parent["id"]),) if parent else (),
                            ref=row["id"],
                            glossary=row["glossary"]["name"],
                        )
                    )
                after = (page.get("paging") or {}).get("after")
                if not after:
                    return terms
                params = {"limit": self.glossary_page_size, "fields": "parent", "after": after}

    def publishes(self, org_id: str, term: CatalogTerm) -> bool:  # REQ-2247
        """A term of the org's Provisa glossary; its role groups are terms of it too."""
        return term.glossary == _glossary_name(org_id)
