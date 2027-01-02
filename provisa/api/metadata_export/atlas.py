# Copyright (c) 2026 Kenneth Stott
# Canary: 1c7a4e60-92fd-4d3b-a0b1-5e8f2c94d713
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Apache Atlas adapter, and with it Microsoft Purview (REQ-1069).

Purview's ingestion API is Atlas-API-compatible: the same ``/api/atlas/v2`` routes, the same
entity envelope, the same RDBMS type model. The only difference is how a request authenticates
— Purview takes an Entra ID client-credentials token, which ``auth_mode: entra`` obtains here
(REQ-1068). One adapter therefore covers both, and the endpoint decides which one is talked to.

The mapping is the Atlas RDBMS model, because it is the one type set both products ship:

* a Provisa source becomes an ``rdbms_instance``, and one ``rdbms_db`` under it;
* a table becomes an ``rdbms_table`` and its columns ``rdbms_column``, linked to their parents
  by the relationship attributes Atlas defines between those types;
* a governance signal becomes an Atlas *classification* on the asset, carrying the signal and
  the rule id but never the rule body (REQ-1071);
* an approved relationship and a domain become entity attributes rather than Atlas structures:
  Atlas models a foreign key it discovered, and a steward-approved join is not that;
* column lineage becomes a ``Process`` entity per derived table, with ``inputs``/``outputs``
  and the compiled transform recorded on it (REQ-1070).

Every entity carries a stable ``qualifiedName``, which is the key Atlas upserts on — that is
what makes the scheduled reconcile (REQ-1072) idempotent.
"""

# Requirements: REQ-1068, REQ-1069, REQ-1070, REQ-1071, REQ-1387

from __future__ import annotations

import asyncio
import base64
import json

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from provisa.core.http_failure import describe_http_failure
from provisa.api.metadata_export.provider import (
    AssetError,
    AssetRefStub,
    MetadataExport,
    PublishResult,
)
from provisa.api.metadata_export.model import junction_payload, previous_uris_payload
from provisa.api.metadata_export.refs import glossary_uri, terms_prefix
from provisa.api.metadata_export.registry import register_provider
from provisa.security import sandbox_egress  # REQ-2006: held to public destinations
from provisa.security.redaction import note_token_answer

if TYPE_CHECKING:
    from provisa.api.metadata_export.model import (
        ColumnAsset,
        DataProductAsset,
        DomainAsset,
        GlossaryTermAsset,
        MetadataSnapshot,
        SourceAsset,
        TableAsset,
    )

# Every Provisa-projected classification is prefixed, so a catalog admin can tell governance
# Provisa enforces from a classification curated inside Atlas.
CLASSIFICATION_PREFIX = "provisa_"

# Atlas addresses an entity by qualifiedName, and its convention is <path>@<cluster>. The
# cluster name is the qualifier for "which deployment does this asset live in"; Provisa's
# governed config is the deployment, so every published name ends in it.
CLUSTER = "provisa"

# Where a table's domain and approved relationships are published, as one JSON document: an
# attribute Provisa owns, declared on ``provisa_table`` (REQ-1388). Never ``userDescription``,
# which the catalog hands to people (REQ-1389, REQ-2296). Atlan's built-in types declare no such
# attribute, so its adapter sends the document as custom metadata instead.
GOVERNANCE_ATTRIBUTE = "provisaGovernance"

# REQ-2261: the environment a table was published from and its stage, so a catalog can tell
# production assets from others. They ride Atlas's ``customAttributes`` map (the entity's
# user-defined properties), which needs no typedef: a provisa_* typedef that already exists is
# never updated, so a typed attribute added later would be dropped by every existing Atlas.
ENVIRONMENT_ATTRIBUTE = "provisaEnvironment"
STAGE_ATTRIBUTE = "provisaStage"
# REQ-2294: the Provisa URIs an asset had before, beside its ``provisaUri``, on the same map for
# the same reason; numbered from 1, oldest first.
PREVIOUS_URI_ATTRIBUTE = "provisaPreviousUri"

# The Entra scope Purview's data-plane accepts. Purview does not take a Graph token; this is
# the resource id its Atlas endpoint authenticates against.
PURVIEW_SCOPE = "https://purview.azure.net/.default"


@dataclass
class AtlasEntity:  # REQ-1069
    """One Atlas entity, and the Provisa asset it reports failures against.

    ``guid`` is the negative placeholder Atlas requires on a create: a bulk request refers to
    its own not-yet-created entities by these, and the server swaps in real guids.
    """

    asset: Any
    kind: str
    type_name: str
    attributes: dict[str, Any]
    guid: str
    classifications: list[dict[str, Any]] = field(default_factory=list)
    relationships: dict[str, Any] = field(default_factory=dict)
    # Atlan's bulk route adds to and removes from a relationship list without replacing it
    # (REQ-1389: Provisa's own term assignments beside a steward's).
    append_relationships: dict[str, Any] = field(default_factory=dict)
    remove_relationships: dict[str, Any] = field(default_factory=dict)
    # Atlas's user-defined string properties on the entity (REQ-2261).
    custom_attributes: dict[str, str] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "typeName": self.type_name,
            "guid": self.guid,
            "attributes": self.attributes,
        }
        if self.classifications:
            body["classifications"] = self.classifications
        if self.custom_attributes:
            body["customAttributes"] = self.custom_attributes
        if self.relationships:
            body["relationshipAttributes"] = self.relationships
        if self.append_relationships:
            body["appendRelationshipAttributes"] = self.append_relationships
        if self.remove_relationships:
            body["removeRelationshipAttributes"] = self.remove_relationships
        return body


def environment_attributes(snapshot: MetadataSnapshot) -> dict[str, str]:  # REQ-2261
    """The environment and its stage as custom attributes; none without an environment."""
    if snapshot.environment is None:
        return {}
    return {
        ENVIRONMENT_ATTRIBUTE: snapshot.environment.name,
        STAGE_ATTRIBUTE: snapshot.environment.stage,
    }


def previous_uri_attributes(
    asset: SourceAsset | TableAsset | ColumnAsset | DataProductAsset,
) -> dict[str, str]:  # REQ-2294
    """The URIs ``asset`` had before a rename or a move, oldest first, one custom attribute each:
    Atlas caps a custom attribute's value at 500 characters, which a joined list would pass."""
    return {f"{PREVIOUS_URI_ATTRIBUTE}_{n}": uri for n, uri in enumerate(asset.previous_uris, 1)}


def _qualified(*parts: str) -> str:
    return f"{'.'.join(parts)}@{CLUSTER}"


def _instance_qn(source_id: str) -> str:
    return _qualified(source_id)


def _db_qn(source_id: str) -> str:
    return _qualified(source_id, "default")


def _table_qn(table: TableAsset) -> str:
    return _qualified(*table.ref.parts)


def _column_qn(table: TableAsset, column_name: str) -> str:
    return _qualified(*table.ref.parts, column_name)


def _data_product_qn(product: DataProductAsset) -> str:  # REQ-1634
    return _qualified("data-product", product.id)


# REQ-1388: Provisa-native Atlas entity types. The rdbms_* transport misrepresents every
# non-database source as an RDBMS and cannot carry typed Provisa attributes; these types
# state what the model actually holds. provisa_table/provisa_column extend DataSet so the
# built-in Process lineage keeps working; provisa_source extends Asset.
PROVISA_SOURCE_TYPE = "provisa_source"
PROVISA_TABLE_TYPE = "provisa_table"
PROVISA_COLUMN_TYPE = "provisa_column"
# REQ-1634: a data product groups existing tables — it never owns/contains them, so it is a
# top-level Asset carrying an AGGREGATION relationship, not another DataSet in the composition.
PROVISA_DATA_PRODUCT_TYPE = "provisa_data_product"


def _attr_def(name: str, type_name: str = "string") -> dict[str, Any]:
    return {
        "name": name,
        "typeName": type_name,
        "isOptional": True,
        "cardinality": "SINGLE",
        "isUnique": False,
        "isIndexable": False,
    }


def entity_type_defs() -> list[dict[str, Any]]:  # REQ-1388
    return [
        {
            "name": PROVISA_SOURCE_TYPE,
            "description": "A federated source governed by Provisa.",
            "serviceType": "provisa",
            "superTypes": ["Asset"],
            "attributeDefs": [_attr_def("sourceType"), _attr_def("provisaUri")],
        },
        {
            "name": PROVISA_TABLE_TYPE,
            "description": "A governed Provisa table.",
            "serviceType": "provisa",
            "superTypes": ["DataSet"],
            "attributeDefs": [
                _attr_def("provisaUri"),
                _attr_def("provisaDomain"),
                # REQ-1389: the governance document lives in a Provisa-OWNED typed
                # attribute, never in userDescription — that field belongs to humans.
                _attr_def("provisaGovernance"),
            ],
        },
        {
            "name": PROVISA_COLUMN_TYPE,
            "description": "A governed Provisa column.",
            "serviceType": "provisa",
            "superTypes": ["DataSet"],
            "attributeDefs": [_attr_def("dataType"), _attr_def("provisaUri")],
        },
        {
            "name": PROVISA_DATA_PRODUCT_TYPE,  # REQ-1634
            "description": "A Provisa data product grouping existing tables across domains.",
            "serviceType": "provisa",
            "superTypes": ["Asset"],
            # `owner` is inherited from Atlas's Asset (a string attribute); redeclaring it here
            # makes Atlas refuse the whole typedef batch (ATLAS-400-00-09E "Attribute already
            # exists in another parent type: Asset"). to_entities sets it on the entity as-is.
            "attributeDefs": [
                _attr_def("provisaDomain"),
                _attr_def("provisaUri"),
                # REQ-2118: the product's ODPS fields, as one JSON document by ODPS name.
                _attr_def("provisaOdps"),
            ],
        },
    ]


def relationship_type_defs() -> list[dict[str, Any]]:  # REQ-1388
    def _composition(
        name: str, container: str, contained: str, plural: str, singular: str, category: str
    ):
        return {
            "name": name,
            "serviceType": "provisa",
            "relationshipCategory": category,
            "propagateTags": "NONE",
            "endDef1": {
                "type": container,
                "name": plural,
                "isContainer": True,
                "cardinality": "SET",
            },
            "endDef2": {
                "type": contained,
                "name": singular,
                "isContainer": False,
                "cardinality": "SINGLE",
            },
        }

    def _aggregation(name: str, owner: str, member: str, plural: str, singular: str):
        # REQ-1634: a data product's member tables are pre-existing assets it does not own
        # (unlike source→table/table→column composition), so this is AGGREGATION, which Atlas
        # never cascade-deletes — removing the product never deletes a table. Atlas still requires
        # exactly one AGGREGATION end to be the container (ATLAS-400-00-032), so the product is.
        return {
            "name": name,
            "serviceType": "provisa",
            "relationshipCategory": "AGGREGATION",
            "propagateTags": "NONE",
            "endDef1": {
                "type": owner,
                "name": plural,
                "isContainer": True,
                "cardinality": "SET",
            },
            "endDef2": {
                "type": member,
                "name": singular,
                "isContainer": False,
                "cardinality": "SET",
            },
        }

    return [
        # AGGREGATION, not COMPOSITION: Atlas makes a COMPOSITION's contained end mandatory, and a
        # view is a provisa_table read from no source, so it has no source to name.
        _composition(
            "provisa_source_tables",
            PROVISA_SOURCE_TYPE,
            PROVISA_TABLE_TYPE,
            "tables",
            "source",
            "AGGREGATION",
        ),
        _composition(
            "provisa_table_columns",
            PROVISA_TABLE_TYPE,
            PROVISA_COLUMN_TYPE,
            "columns",
            "table",
            "COMPOSITION",
        ),
        _aggregation(
            "provisa_data_product_members",
            PROVISA_DATA_PRODUCT_TYPE,
            PROVISA_TABLE_TYPE,
            "members",
            "dataProducts",
        ),
    ]


def _classification_name(signal: str) -> str:
    return f"{CLASSIFICATION_PREFIX}{signal}"


def _classifications(snapshot: MetadataSnapshot, asset_fqn: str) -> list[dict[str, Any]]:
    """The governance classifications on one asset, with the rule that imposes each.

    The attributes name the rule and the roles it applies to. They never carry the rule body:
    a mask pattern published beside the masked column is the bypass instruction (REQ-1071).
    """
    governance = [
        {
            "typeName": _classification_name(tag.signal.value),
            "attributes": {
                "ruleId": tag.rule_id,
                "restrictedRoles": list(tag.restricted_roles),
                "exemptRoles": list(tag.exempt_roles),
            },
        }
        for tag in snapshot.governance_tags
        if tag.asset.fqn() == asset_fqn
    ]
    # REQ-1378: registry tags (system and user) on this asset publish as classifications
    # through the same prefixed namespace; relationship tags never reach here (edges cannot
    # carry classifications on Atlas — they ride the governance document instead).
    registry = [
        {
            "typeName": _classification_name(tag.tag_id),
            "attributes": {
                "system": tag.is_system,
                **({"reason": tag.reason} if tag.reason else {}),
                **({"expiresOn": tag.expires_on} if tag.expires_on else {}),
            },
        }
        for tag in snapshot.model_tags
        if tag.asset is not None and tag.asset.fqn() == asset_fqn
    ]
    return governance + registry


def classification_defs(snapshot: MetadataSnapshot) -> list[dict[str, Any]]:
    """Typedefs for the signals the snapshot actually carries.

    Atlas rejects a classification whose typedef does not exist, so these are registered before
    the entities that reference them.
    """
    return [
        {
            "name": _classification_name(signal),
            "description": f"Provisa enforces a {signal.replace('_', ' ')} policy here.",
            "superTypes": [],
            "attributeDefs": [
                {
                    "name": "ruleId",
                    "typeName": "string",
                    "isOptional": True,
                    "cardinality": "SINGLE",
                    "isUnique": False,
                    "isIndexable": False,
                },
                {
                    "name": "restrictedRoles",
                    "typeName": "array<string>",
                    "isOptional": True,
                    "cardinality": "SET",
                    "isUnique": False,
                    "isIndexable": False,
                },
                {
                    "name": "exemptRoles",
                    "typeName": "array<string>",
                    "isOptional": True,
                    "cardinality": "SET",
                    "isUnique": False,
                    "isIndexable": False,
                },
            ],
        }
        for signal in sorted({tag.signal.value for tag in snapshot.governance_tags})
    ] + [
        # REQ-1378: a typedef per registry tag the snapshot carries — Atlas rejects a
        # classification whose typedef is unregistered, exactly as with the signals above.
        {
            "name": _classification_name(tag_id),
            "description": f"Provisa registry tag {tag_id!r}.",
            "superTypes": [],
            "attributeDefs": [
                {
                    "name": "system",
                    "typeName": "boolean",
                    "isOptional": True,
                    "cardinality": "SINGLE",
                    "isUnique": False,
                    "isIndexable": False,
                },
                {
                    "name": "reason",
                    "typeName": "string",
                    "isOptional": True,
                    "cardinality": "SINGLE",
                    "isUnique": False,
                    "isIndexable": False,
                },
                {
                    "name": "expiresOn",
                    "typeName": "string",
                    "isOptional": True,
                    "cardinality": "SINGLE",
                    "isUnique": False,
                    "isIndexable": False,
                },
            ],
        }
        for tag_id in sorted({tag.tag_id for tag in snapshot.model_tags if tag.asset is not None})
    ]


def _governance_document(
    snapshot: MetadataSnapshot, table: TableAsset, domain: DomainAsset | None
) -> str | None:
    """The domain and the approved relationships of one table, as a JSON document.

    Returns None when the table has neither, so a table without them publishes with the field
    absent rather than with an empty structure a reader would have to interpret.
    """
    body: dict[str, Any] = {}
    if domain is not None:
        # REQ-609: a domain with no steward publishes as pending. Naming a placeholder owner
        # would report accountability nobody holds.
        body["domain"] = {
            "id": domain.id,
            "description": domain.description,
            "steward": domain.steward.id if domain.steward is not None else None,
            "pending": domain.pending,
            **({"tags": list(domain.tags)} if domain.tags else {}),  # REQ-1377
        }
    edges = [edge for edge in snapshot.relationships if edge.source.fqn() == table.ref.fqn()]
    if edges:
        # REQ-1378 asymmetry: Atlas classifications attach to entities, not relationship
        # edges, so a relationship's registry tags ride its governance-document entry.
        edge_tags: dict[str, list[str]] = {}
        for tag in snapshot.model_tags:
            if tag.relationship_id is not None:
                edge_tags.setdefault(tag.relationship_id, []).append(tag.tag_id)
        body["approvedRelationships"] = [
            {
                "id": edge.id,
                "uri": edge.semantic_uri,  # REQ-1385
                **previous_uris_payload(edge),  # REQ-2294
                "target": edge.target.fqn() if edge.target is not None else None,
                "sourceColumn": edge.source_column,
                "targetColumn": edge.target_column,
                "cardinality": edge.cardinality,
                "alias": edge.alias,
                "owner": edge.owner.id if edge.owner is not None else None,
                "version": edge.version,
                "needsReview": edge.needs_review,
                # REQ-1586: kind plus, on a junction-backed edge, the associative table it traverses.
                **junction_payload(edge),
                **({"tags": sorted(edge_tags[edge.id])} if edge.id in edge_tags else {}),
            }
            for edge in edges
        ]
    # REQ-1443: Atlas has no assertion entity type, so the checks a contract makes about this
    # table ride the governance document — the same asymmetry the relationship tags above ride.
    # ``resultsTable`` names where the outcomes land, which is the only pointer a reader has
    # from the observed table back to the scan output.
    asset_prefix = table.ref.fqn()
    assertions = [
        assertion
        for assertion in snapshot.assertions
        if assertion.asset.fqn() == asset_prefix
        or assertion.asset.fqn().startswith(f"{asset_prefix}.")
    ]
    if assertions:
        body["dataQuality"] = [
            {
                "asset": assertion.asset.fqn(),
                "checker": assertion.checker,
                "checkType": assertion.check_type,
                "definition": assertion.definition,
                "severity": assertion.severity,
                "resultsTable": assertion.results_table.fqn(),
                # REQ-1443: the most recent scan's verdict. Atlas has no native DQ result, so it
                # rides the document the governance facts already ride; ``never_run`` says the
                # contract is registered but has not executed, which is a state, not an absence.
                # REQ-392: ``unreadable`` (the publishing role was refused the results table)
                # rides the same document, with the refusal as its ``reason``.
                "outcome": assertion.outcome.as_document(),
            }
            for assertion in assertions
        ]
    # REQ-2375: why the source rows of the entity's records a table holds belong to them.
    rules = snapshot.rules_of(table)
    if rules is not None:
        body["recordRules"] = rules.as_document()
    if not body:
        return None
    return json.dumps(body)


def rebind_to_live_identities(
    entities: list[AtlasEntity], live: dict[str, tuple[str, str]]
) -> int:  # REQ-1389
    """Canonicalize by the Provisa URN: if an entity with the same ``provisaUri`` already
    exists in the catalog under a DIFFERENT qualifiedName (the table re-platformed or was
    physically renamed), the outgoing entity takes the live guid so the publish UPDATES it
    in place — same catalog entity, new binding, human enrichment and lineage intact —
    instead of creating a duplicate and orphaning the enriched one.

    ``live`` maps provisaUri → (guid, qualifiedName) from the catalog. Returns how many
    entities were rebound. References to rebound placeholder guids (containments, lineage
    inputs/outputs) are remapped in the same pass.
    """
    guid_map: dict[str, str] = {}
    for entity in entities:
        uri = entity.attributes.get("provisaUri")
        if not uri:
            continue
        hit = live.get(uri)
        if hit is None:
            continue
        live_guid, live_qn = hit
        if live_qn != entity.attributes.get("qualifiedName"):
            guid_map[entity.guid] = live_guid
            entity.guid = live_guid
    if not guid_map:
        return 0
    remap_references(entities, guid_map)
    return len(guid_map)


def remap_references(entities: list[AtlasEntity], guid_map: dict[str, str]) -> None:
    """Point every reference to a guid in ``guid_map`` (containments, lineage inputs/outputs)
    at the guid it maps to."""
    for entity in entities:
        for value in entity.relationships.values():
            # A SET-cardinality end (e.g. a data product's "members") carries a list of refs
            # rather than the single-ref dict a SINGLE-cardinality end carries — REQ-1634.
            refs = value if isinstance(value, list) else [value]
            for ref in refs:
                if isinstance(ref, dict) and ref.get("guid") in guid_map:
                    ref["guid"] = guid_map[ref["guid"]]
        for key in ("inputs", "outputs"):
            for ref in entity.attributes.get(key) or []:
                if isinstance(ref, dict) and ref.get("guid") in guid_map:
                    ref["guid"] = guid_map[ref["guid"]]


def to_native_entities(snapshot: MetadataSnapshot) -> list[AtlasEntity]:  # REQ-1388/1389
    """The snapshot as Provisa-native Atlas entities: source → table → column.

    One level per model concept (no rdbms instance/db split — Provisa has sources, not
    database servers). Business names present; the physical address stays in qualifiedName.
    The governance document rides the typed ``provisaGovernance`` attribute — NEVER
    ``userDescription``, which belongs to humans in the catalog (REQ-1389).
    """
    entities: list[AtlasEntity] = []
    guid = _GuidCounter()
    source_guids: dict[str, str] = {}
    table_guids: dict[str, str] = {}
    domain_by_id = {domain.id: domain for domain in snapshot.domains}

    # A provisa_table's source end is mandatory (ATLAS-404-00-007), so a view is seated in the
    # derived layer's container.
    for source in snapshot.container_sources():
        source_guid = guid.next()
        source_guids[source.id] = source_guid
        entities.append(
            AtlasEntity(
                asset=source.ref,
                kind="source",
                type_name=PROVISA_SOURCE_TYPE,
                guid=source_guid,
                attributes={
                    "qualifiedName": _instance_qn(source.id),
                    "name": source.id,
                    "description": source.description,
                    "sourceType": source.source_type,
                    "provisaUri": source.semantic_uri,
                },
                classifications=_classifications(snapshot, source.ref.fqn()),
                custom_attributes=previous_uri_attributes(source),
            )
        )

    for table in snapshot.tables:
        table_guid = guid.next()
        table_guids[table.ref.fqn()] = table_guid
        attributes: dict[str, Any] = {
            "qualifiedName": _table_qn(table),
            "name": table.aliases[0] if table.aliases else table.name,
            "description": table.description,
            "provisaUri": table.semantic_uri,
        }
        domain = domain_by_id[table.domain_id] if table.domain_id else None
        if table.domain_id:
            attributes["provisaDomain"] = table.domain_id
        if domain is not None and domain.steward is not None:
            # REQ-609: the steward is a Provisa-owned accountability fact.
            attributes["owner"] = domain.steward.id
        governance_doc = _governance_document(snapshot, table, domain)
        if governance_doc is not None:
            attributes[GOVERNANCE_ATTRIBUTE] = governance_doc
        entities.append(
            AtlasEntity(
                asset=table.ref,
                kind="table",
                type_name=PROVISA_TABLE_TYPE,
                guid=table_guid,
                attributes=attributes,
                classifications=_classifications(snapshot, table.ref.fqn()),
                relationships={"source": {"guid": source_guids[table.ref.parts[0]]}},
                custom_attributes={
                    **environment_attributes(snapshot),
                    **previous_uri_attributes(table),
                },
            )
        )
        for column in table.columns:
            entities.append(
                AtlasEntity(
                    asset=column.ref,
                    kind="column",
                    type_name=PROVISA_COLUMN_TYPE,
                    guid=guid.next(),
                    attributes={
                        "qualifiedName": _column_qn(table, column.name),
                        "name": column.aliases[0] if column.aliases else column.name,
                        "description": column.description,
                        "dataType": column.data_type,
                        "provisaUri": column.semantic_uri,
                    },
                    classifications=_classifications(snapshot, column.ref.fqn()),
                    custom_attributes=previous_uri_attributes(column),
                    relationships={"table": {"guid": table_guid}},
                )
            )

    entities.extend(_data_product_entities(snapshot, guid, PROVISA_TABLE_TYPE, table_guids))
    entities.extend(_lineage_entities(snapshot, guid, table_guids))
    return entities


def _data_product_entities(
    snapshot: MetadataSnapshot,
    guid: _GuidCounter,
    member_type_name: str,
    table_guids: dict[str, str],
) -> list[AtlasEntity]:  # REQ-1634
    """One ``provisa_data_product`` entity per DataProductAsset, aggregating its member tables.

    A member absent from ``table_guids`` (not exported in this snapshot) is a builder fault —
    ``DataProductAsset.members`` is built from the same exported tables, so a miss here means
    the two collections have already diverged upstream, not something to skip past silently.
    """
    entities: list[AtlasEntity] = []
    for product in snapshot.data_products:
        entities.append(
            AtlasEntity(
                asset=product.ref,
                kind="data_product",
                type_name=PROVISA_DATA_PRODUCT_TYPE,
                guid=guid.next(),
                attributes={
                    "qualifiedName": _data_product_qn(product),
                    "name": product.name or product.id,
                    "description": product.description,
                    "provisaDomain": product.domain_id,
                    "provisaUri": product.semantic_uri,
                    "provisaOdps": json.dumps(product.odps_fields(), sort_keys=True),
                    **({"owner": product.owner.id} if product.owner is not None else {}),
                },
                classifications=_classifications(snapshot, product.ref.fqn()),
                custom_attributes=previous_uri_attributes(product),
                relationships={
                    "members": [
                        {"guid": table_guids[member.fqn()], "typeName": member_type_name}
                        for member in product.members
                    ]
                },
            )
        )
    return entities


def to_entities(snapshot: MetadataSnapshot) -> list[AtlasEntity]:
    """The snapshot as Atlas entities, parents before the children that reference them.

    A bulk request is resolved in order, and a child naming a parent guid that appears later is
    rejected — so the order is the contract rather than a preference.
    """
    entities: list[AtlasEntity] = []
    guid = _GuidCounter()
    db_guids: dict[str, str] = {}
    table_guids: dict[str, str] = {}

    for source in snapshot.sources:
        instance_guid = guid.next()
        entities.append(
            AtlasEntity(
                asset=source.ref,
                kind="instance",
                type_name="rdbms_instance",
                guid=instance_guid,
                attributes={
                    "qualifiedName": _instance_qn(source.id),
                    "name": source.id,
                    "description": source.description,
                    # What the asset is federated FROM, recorded as the platform rather than as
                    # a connection: Atlas is never handed a route to the source, because
                    # Provisa is the only path on which governance is enforced.
                    "rdbms_type": source.source_type,
                    "platform": "provisa",
                    "protocol": "provisa",
                    # REQ-1385: business-identity address; qualifiedName stays physical.
                    "provisaUri": source.semantic_uri,
                },
                # REQ-1377: source-level registry tags land on the instance entity — the
                # asset a catalog reader identifies as "the source".
                classifications=_classifications(snapshot, source.ref.fqn()),
                custom_attributes=previous_uri_attributes(source),
            )
        )
        db_guid = guid.next()
        db_guids[source.id] = db_guid
        entities.append(
            AtlasEntity(
                asset=source.ref,
                kind="database",
                type_name="rdbms_db",
                guid=db_guid,
                attributes={
                    "qualifiedName": _db_qn(source.id),
                    # The source id, not a literal "default": six sources otherwise render
                    # as six indistinguishable "default" databases in the catalog list.
                    "name": source.id,
                    "description": source.description,
                },
                relationships={"instance": {"guid": instance_guid}},
            )
        )

    domain_by_id = {domain.id: domain for domain in snapshot.domains}
    for table in snapshot.tables:
        source_id = table.ref.parts[0]
        table_guid = guid.next()
        table_guids[table.ref.fqn()] = table_guid
        attributes: dict[str, Any] = {
            "qualifiedName": _table_qn(table),
            # REQ-1385: the presented name is the BUSINESS name (alias when set); the
            # physical identity stays in qualifiedName — the binding, not the identity.
            "name": table.aliases[0] if table.aliases else table.name,
            "description": table.description,
            "provisaUri": table.semantic_uri,
        }
        # A domain Provisa governs but the snapshot did not carry is a builder fault, not a
        # condition to paper over: publishing the table with no domain would report it as
        # ungoverned, so the lookup is direct and raises.
        domain = domain_by_id[table.domain_id] if table.domain_id else None
        if domain is not None and domain.steward is not None:
            # Atlas's own accountability field, so the steward shows where a catalog reader
            # already looks for an owner rather than only inside Provisa's JSON document.
            attributes["owner"] = domain.steward.id
        governance_doc = _governance_document(snapshot, table, domain)
        if governance_doc is not None:
            attributes[GOVERNANCE_ATTRIBUTE] = governance_doc
        entities.append(
            AtlasEntity(
                asset=table.ref,
                kind="table",
                type_name="rdbms_table",
                guid=table_guid,
                attributes=attributes,
                classifications=_classifications(snapshot, table.ref.fqn()),
                # A view is Provisa's own, read from no source: it has no database container.
                relationships={} if table.is_view else {"db": {"guid": db_guids[source_id]}},
                custom_attributes={
                    **environment_attributes(snapshot),
                    **previous_uri_attributes(table),
                },
            )
        )
        for column in table.columns:
            column_attributes: dict[str, Any] = {
                "qualifiedName": _column_qn(table, column.name),
                # REQ-1385: business name presented, physical in qualifiedName.
                "name": column.aliases[0] if column.aliases else column.name,
                "description": column.description,
                "data_type": column.data_type,
                "provisaUri": column.semantic_uri,
            }
            entities.append(
                AtlasEntity(
                    asset=column.ref,
                    kind="column",
                    type_name="rdbms_column",
                    guid=guid.next(),
                    attributes=column_attributes,
                    classifications=_classifications(snapshot, column.ref.fqn()),
                    custom_attributes=previous_uri_attributes(column),
                    relationships={"table": {"guid": table_guid}},
                )
            )

    entities.extend(_data_product_entities(snapshot, guid, "rdbms_table", table_guids))
    entities.extend(_lineage_entities(snapshot, guid, table_guids))
    return entities


class _GuidCounter:
    """Negative placeholder guids, which is how a bulk request refers to its own entities."""

    def __init__(self) -> None:
        self._next = -1

    def next(self) -> str:
        value = str(self._next)
        self._next -= 1
        return value


def _lineage_entities(
    snapshot: MetadataSnapshot, guid: _GuidCounter, table_guids: dict[str, str]
) -> list[AtlasEntity]:
    """One ``Process`` per derived table, carrying its inputs, output and transforms.

    Atlas models lineage as a process between datasets rather than as an edge, and it has no
    column-level lineage type — so the column pairs and the compiled transform ride on the
    process as a JSON document, which keeps the derivation explainable instead of reducing it
    to a table-to-table dependency.
    """
    table_by_prefix = {table.ref.fqn(): table for table in snapshot.tables}
    by_downstream: dict[str, list[Any]] = {}
    for edge in snapshot.lineage:
        by_downstream.setdefault(".".join(edge.downstream.parts[:-1]), []).append(edge)

    entities: list[AtlasEntity] = []
    for downstream_prefix, edges in by_downstream.items():
        downstream = table_by_prefix[downstream_prefix]
        upstreams = sorted({".".join(edge.upstream.parts[:-1]) for edge in edges})
        entities.append(
            AtlasEntity(
                asset=downstream.ref,
                kind="lineage",
                type_name="Process",
                guid=guid.next(),
                attributes={
                    "qualifiedName": _qualified(*downstream.ref.parts, "derivation"),
                    "name": f"{downstream.ref.fqn()} derivation",
                    "description": json.dumps(
                        [
                            {
                                "from": edge.upstream.fqn(),
                                "to": edge.downstream.fqn(),
                                "transforms": list(edge.transforms),
                            }
                            for edge in edges
                        ]
                    ),
                    # By guid rather than by qualifiedName. Atlas resolves a referenced entity
                    # against what is already committed, not against the rest of the same
                    # request, so naming a table this publish is creating gets ATLAS-404 —
                    # the placeholder guid is the only reference that resolves inside a batch.
                    "inputs": [{"guid": table_guids[prefix]} for prefix in upstreams],
                    "outputs": [{"guid": table_guids[downstream_prefix]}],
                },
            )
        )
    return entities


# --- Business glossary (REQ-1387) -----------------------------------------------------------

GLOSSARY_NAME = "Provisa Glossary"

# Atlas terms have no deprecated flag. The marker is a shortDescription prefix rather than a
# classification: a classification on a term needs its typedef plus the per-guid entity
# classification routes, which Purview's Atlas-compatible surface does not expose for
# glossary objects — a prefix both products render in every term list is the one marker that
# reaches every reader. Provisa owns ONLY the prefix: the merge re-derives it from the
# snapshot and preserves whatever a steward wrote after it.
DEPRECATION_MARKER = "[DEPRECATED]"

# REQ-2141: the key a term's ontology role rides under in the glossary term's
# ``additionalAttributes`` map, the free-form map Atlas's own glossary model carries for this.
# Provisa owns only this key; every other entry in the map is a steward's.
ROLE_ATTRIBUTE = "provisaRole"

# REQ-1387: the closed Provisa term-edge set onto Atlas's native term relations.
#   KIND_OF             → isA             (Atlas's classifies/isA taxonomy pair, seen from
#                                          the child)
#   SYNONYM_OF          → synonyms
#   RELATED_TO          → seeAlso
#   PART_OF             → seeAlso         Atlas has no compositional term relation.
#                                          validValuesFor was considered and rejected: it
#                                          asserts an enumeration ("these are the valid
#                                          values of"), a semantics PART_OF does not carry.
#                                          seeAlso is the closest native relation that claims
#                                          nothing PART_OF lacks; the exact Provisa kind
#                                          stays authoritative in Provisa itself.
#   VALID_VALUE_OF      → validValuesFor  written from the value term, which is exactly
#                                          Atlas's own end for this pair.
#   PREFERRED_TERM_FOR  → preferredToTerms  written from the preferred term ("preferred to
#                                          these terms") — the matching end.
#   TRANSLATION_OF      → translatedTerms  written from the translation, listing the
#                                          original(s) it was translated from.
#   ANTONYM_OF          → antonyms        symmetric; either endpoint may write it.
#   REPLACES            → seeAlso         Atlas's replacementTerms/replacedBy pair is
#                                          directional the other way (written from the
#                                          DEPRECATED term, not the successor this map's
#                                          ``from`` side is), so applying it here would
#                                          assert the reverse of what REPLACES means. seeAlso
#                                          avoids the false claim; deprecation direction stays
#                                          authoritative in Provisa.
#   DERIVED_FROM        → seeAlso         Atlas has no lineage-flavored term relation.
TERM_RELATION_MAP = {
    "KIND_OF": "isA",
    "SYNONYM_OF": "synonyms",
    "RELATED_TO": "seeAlso",
    "PART_OF": "seeAlso",
    "VALID_VALUE_OF": "validValuesFor",
    "PREFERRED_TERM_FOR": "preferredToTerms",
    "TRANSLATION_OF": "translatedTerms",
    "ANTONYM_OF": "antonyms",
    "REPLACES": "seeAlso",
    "DERIVED_FROM": "seeAlso",
}


# REQ-1389 (amended): a term-to-entity assignment Provisa makes is an AtlasGlossarySemanticAssignment
# relationship carrying these attributes. ``source`` is the ownership test -- Provisa writes and
# withdraws only assignments whose source is Provisa; every other assignment is a person's and
# stands. Atlas's glossary model types the relationship's ``status`` as
# AtlasGlossaryTermRelationshipStatus (DRAFT, ACTIVE, DEPRECATED, OBSOLETE, OTHER), not the
# assignment-header enum DISCOVERED belongs to; it refuses DISCOVERED (ATLAS-404-00-00D). A
# Provisa assignment comes from the governed model, so it is ACTIVE.
SEMANTIC_ASSIGNMENT = "AtlasGlossarySemanticAssignment"
ASSIGNMENT_SOURCE = "provisa"
ASSIGNMENT_ATTRIBUTES = {
    "source": ASSIGNMENT_SOURCE,
    "createdBy": ASSIGNMENT_SOURCE,
    "status": "ACTIVE",
    "description": "Assigned by Provisa from the term's grounding in the governed model.",
}


def _is_provisa_assignment(assigned: dict[str, Any]) -> bool:
    attributes = (assigned.get("relationshipAttributes") or {}).get("attributes") or {}
    return attributes.get("source") == ASSIGNMENT_SOURCE


def _glossary_qn(org_id: str) -> str:
    """The Provisa-owned container's stable per-org qualifiedName (REQ-1387)."""
    return f"provisa_glossary.{org_id}@{CLUSTER}"


def _term_qn(glossary_qn: str, name: str) -> str:
    """Atlas's own term addressing convention: ``<term>@<glossary qualifiedName>``."""
    return f"{name}@{glossary_qn}"


def _term_short_description(live: str | None, deprecated: bool) -> str:
    """Re-derive Provisa's deprecation prefix, preserving the steward's own text after it."""
    text = (live or "").strip()
    if text.startswith(DEPRECATION_MARKER):
        text = text[len(DEPRECATION_MARKER) :].strip()
    if deprecated:
        return f"{DEPRECATION_MARKER} {text}".strip()
    return text


@register_provider
class AtlasExport(MetadataExport):  # REQ-1069
    """Publish a snapshot to Apache Atlas, or to Microsoft Purview's Atlas-compatible API."""

    provider_name = "atlas"

    # The route prefix and the type-registration route. Both are attributes so a vendor whose
    # API is Atlas-shaped but differently mounted (Atlan) is a subclass rather than a fork.
    entity_bulk_path = "/api/atlas/v2/entity/bulk"
    typedefs_path = "/api/atlas/v2/types/typedefs"
    classificationdef_path = "/api/atlas/v2/types/classificationdef/name"
    entitydef_path = "/api/atlas/v2/types/entitydef/name"
    relationshipdef_path = "/api/atlas/v2/types/relationshipdef/name"
    unique_attr_path = "/api/atlas/v2/entity/uniqueAttribute/type"
    entity_guid_path = "/api/atlas/v2/entity/guid"
    search_basic_path = "/api/atlas/v2/search/basic"
    health_path = "/api/atlas/v2/types/typedefs/headers"
    # REQ-1387: the native glossary routes. Attributes for the same reason as the entity
    # routes above — an Atlas-shaped vendor with a different mount is a subclass, not a fork.
    glossary_path = "/api/atlas/v2/glossary"
    glossary_term_path = "/api/atlas/v2/glossary/term"
    # REQ-1389: reconcile provisa_* classifications after the bulk upsert — Atlas applies
    # classifications only on CREATE, so updates need the read-merge pass.
    classification_merge = True
    # REQ-1389: whether the basic-search index is read to rebind an entity no stored binding
    # names. The stored binding is the identity of record either way.
    live_search = True

    def _url(self, path: str) -> str:
        return f"{self._config.endpoint.rstrip('/')}{path}"

    async def _bearer(self, client: httpx.AsyncClient) -> str:
        """The credential this publish authenticates with.

        ``entra`` exchanges the client-credentials grant for a Purview data-plane token; the
        other modes carry a credential the administrator already configured.
        """
        if self._config.auth_mode == "entra":
            response = await client.post(
                f"https://login.microsoftonline.com/{self._config.entra_tenant_id}"
                "/oauth2/v2.0/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._config.entra_client_id,
                    "client_secret": self._config.entra_client_secret.get_secret_value(),
                    "scope": PURVIEW_SCOPE,
                },
            )
            response.raise_for_status()
            answered = response.json()
            note_token_answer(answered, f"export {self._config.id}")
            return answered["access_token"]
        return self._config.token.get_secret_value() or self._config.api_key.get_secret_value()

    async def _headers(self, client: httpx.AsyncClient) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._config.auth_mode == "basic":
            # Apache Atlas's own default authentication. Its API answers a bearer token with
            # 401, so a deployment against stock Atlas configures this mode and the credential
            # is sent as the HTTP basic pair the server expects.
            secret = (
                self._config.token.get_secret_value() or self._config.api_key.get_secret_value()
            )
            pair = base64.b64encode(f"{self._config.username}:{secret}".encode()).decode()
            headers["Authorization"] = f"Basic {pair}"
            return headers
        bearer = await self._bearer(client)
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        return headers

    async def _register_classifications(
        self, client: httpx.AsyncClient, defs: list[dict[str, Any]], headers: dict[str, str]
    ) -> None:
        """Create the classification typedefs the entities reference.

        A typedef that already exists is left alone rather than updated: Atlas answers a POST
        of an existing typedef with 409, and an update would overwrite whatever a catalog admin
        has since added to it.
        """
        missing = []
        for definition in defs:
            probe = await client.get(
                self._url(f"{self.classificationdef_path}/{definition['name']}"),
                headers=headers,
            )
            if probe.status_code == 404:
                missing.append(definition)
            elif probe.status_code >= 400:
                probe.raise_for_status()
        if not missing:
            return
        response = await client.post(
            self._url(self.typedefs_path),
            json={"classificationDefs": missing},
            headers=headers,
        )
        response.raise_for_status()

    async def _register_native_typedefs(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> None:
        """Ensure the provisa_* entity and relationship typedefs exist (REQ-1388).

        Same contract as classification defs: an existing typedef is left alone — an update
        would overwrite whatever a catalog admin has since added to it.
        """
        missing_entities = []
        for definition in entity_type_defs():
            probe = await client.get(
                self._url(f"{self.entitydef_path}/{definition['name']}"), headers=headers
            )
            if probe.status_code == 404:
                missing_entities.append(definition)
            elif probe.status_code >= 400:
                probe.raise_for_status()
        missing_rels = []
        for definition in relationship_type_defs():
            probe = await client.get(
                self._url(f"{self.relationshipdef_path}/{definition['name']}"), headers=headers
            )
            if probe.status_code == 404:
                missing_rels.append(definition)
            elif probe.status_code >= 400:
                probe.raise_for_status()
        if not missing_entities and not missing_rels:
            return
        response = await client.post(
            self._url(self.typedefs_path),
            json={"entityDefs": missing_entities, "relationshipDefs": missing_rels},
            headers=headers,
        )
        if response.is_error:
            # Atlas states WHY a typedef was refused (errorCode/errorMessage) only in the body;
            # raise_for_status() alone discards it.
            raise httpx.HTTPStatusError(
                f"Atlas refused the provisa_* typedefs ({response.status_code}): {response.text}",
                request=response.request,
                response=response,
            )

    async def _merge_classifications(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        entities: list[AtlasEntity],
        result: PublishResult,
    ) -> None:
        """Read-merge provisa_* classifications per entity (REQ-1389).

        A bulk UPDATE ignores classifications, so each entity is fetched by its stable key
        (typeName + qualifiedName) and only the provisa_-prefixed classifications are
        reconciled: ours are added/updated/removed to match the snapshot; classifications a
        steward attached in the catalog are never touched.
        """
        for entity in entities:
            if entity.kind == "lineage":
                continue
            qn = entity.attributes["qualifiedName"]
            fetch = await client.get(
                self._url(f"{self.unique_attr_path}/{entity.type_name}"),
                params={"attr:qualifiedName": qn, "ignoreRelationships": "true"},
                headers=headers,
            )
            if fetch.status_code >= 400:
                result.errors.append(
                    AssetError(
                        asset=entity.asset,
                        message=f"classification merge fetch failed: HTTP {fetch.status_code}",
                    )
                )
                continue
            live = fetch.json().get("entity", {})
            guid = live.get("guid")
            existing = {
                c["typeName"]: c
                for c in live.get("classifications") or []
                if str(c.get("typeName", "")).startswith(CLASSIFICATION_PREFIX)
            }
            desired = {c["typeName"]: c for c in entity.classifications}
            to_add = [
                {**c, "entityGuid": guid} for name, c in desired.items() if name not in existing
            ]
            to_update = [
                {**c, "entityGuid": guid}
                for name, c in desired.items()
                if name in existing
                and (existing[name].get("attributes") or {}) != (c.get("attributes") or {})
            ]
            to_delete = [name for name in existing if name not in desired]
            try:
                if to_add:
                    (
                        await client.post(
                            self._url(f"{self.entity_guid_path}/{guid}/classifications"),
                            json=to_add,
                            headers=headers,
                        )
                    ).raise_for_status()
                if to_update:
                    (
                        await client.put(
                            self._url(f"{self.entity_guid_path}/{guid}/classifications"),
                            json=to_update,
                            headers=headers,
                        )
                    ).raise_for_status()
                for name in to_delete:
                    resp = await client.delete(
                        self._url(f"{self.entity_guid_path}/{guid}/classification/{name}"),
                        headers=headers,
                    )
                    if resp.status_code != 404:
                        resp.raise_for_status()
            except httpx.HTTPError as exc:
                result.errors.append(
                    AssetError(
                        asset=entity.asset,
                        message=f"classification merge: {describe_http_failure(exc)}",
                    )
                )

    async def publish(self, snapshot: MetadataSnapshot) -> PublishResult:
        result = await self._publish_entities(to_native_entities(snapshot), snapshot)
        if snapshot.glossary_terms or self._departed_terms(snapshot):
            # REQ-1387: the glossary publishes even when no entity does — an abstract term
            # is user vocabulary, not physical binding, and exists without a data product.
            async with httpx.AsyncClient(
                timeout=self._config.timeout_seconds,
                event_hooks=sandbox_egress.endpoint_event_hooks(),
            ) as client:
                headers = await self._headers(client)
                await self._publish_glossary(client, headers, snapshot, result)
        return result

    def _departed_terms(self, snapshot: MetadataSnapshot) -> dict[str, str]:
        """Terms Provisa created that this snapshot no longer carries: URI → guid. They are
        never deleted, but the assignments Provisa made for them are withdrawn (REQ-1389)."""
        prefix = terms_prefix(snapshot.uri_org_id)
        published = {term.semantic_uri for term in snapshot.glossary_terms}
        return {
            uri: guid
            for uri, (guid, _) in self._bindings.items()
            if uri.startswith(prefix) and uri not in published
        }

    async def _ensure_glossary(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        snapshot: MetadataSnapshot,
        result: PublishResult,
    ) -> str:
        """The guid of the Provisa-owned glossary container, created idempotently (REQ-1387).

        Resolution order: the stored binding (the guid captured when a prior publish created
        it — rename-safe and index-lag-safe), then the listing matched by the stable per-org
        qualifiedName, then a create. Glossaries other admins own appear in the listing and
        are never matched, written to, or deleted — the qualifiedName match is the ownership
        test.
        """
        # The binding key for the container itself, beside the per-term semantic URIs (REQ-1389).
        uri = glossary_uri(snapshot.uri_org_id)
        qn = _glossary_qn(snapshot.org_id)
        stored = self._bindings.get(uri)
        if stored is not None:
            result.bindings[uri] = (stored[0], qn)
            return stored[0]
        listing = await client.get(self._url(self.glossary_path), headers=headers)
        listing.raise_for_status()
        for glossary in listing.json() or []:
            if glossary.get("qualifiedName") == qn:
                result.bindings[uri] = (glossary["guid"], qn)
                return glossary["guid"]
        created = await client.post(
            self._url(self.glossary_path),
            json={
                "name": GLOSSARY_NAME,
                "qualifiedName": qn,
                "shortDescription": "Business vocabulary governed by Provisa.",
            },
            headers=headers,
        )
        created.raise_for_status()
        guid = created.json()["guid"]
        result.bindings[uri] = (guid, qn)
        return guid

    async def _upsert_term(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        term: GlossaryTermAsset,
        glossary_guid: str,
        glossary_qn: str,
        result: PublishResult,
        live_terms: dict[str, dict[str, Any]] | None,
    ) -> str | None:
        """Create or update one term inside the Provisa glossary; returns its guid, or None when
        it was refused (reported).

        ``live_terms`` is the Provisa glossary's terms by qualifiedName, read when a term has no
        binding (None: that read failed). A term with no binding whose name is already there is
        Provisa's when it carries ``ROLE_ATTRIBUTE``, which Provisa sets on every term it makes:
        it is updated as if bound, so a catalog that outlived its bindings is not handed a
        duplicate (409). One without the attribute is a person's and is never modified.

        The stored binding is preferred over any name lookup, so a term renamed in Provisa
        UPDATES the same catalog term in place instead of duplicating it. An update is
        read-merge (REQ-1389): it starts from the LIVE term object and overlays only the
        fields Provisa authors — name, qualifiedName, longDescription, anchor and the
        deprecation prefix — so steward-added enrichment (abbreviation, examples, usage,
        assigned entities) survives verbatim. Term-to-entity assignments are HUMAN-OWNED
        (REQ-1389) and are never authored here, ``refs`` notwithstanding.
        """
        term_qn = _term_qn(glossary_qn, term.name)
        # REQ-1387: ``definition`` is Optional in the model; an undefined term publishes with
        # an empty longDescription rather than the string "None".
        # A retired one opens with the note of its ending: Atlas has no deprecation for a term.
        definition = term.described
        stored = self._bindings.get(term.semantic_uri)
        if stored is None:
            if live_terms is None:
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(term.semantic_uri),
                        message=f"term {term.name!r}: not written: the read of the Provisa "
                        "glossary's terms, which tells whether it is already there, failed",
                    )
                )
                return None
            found = live_terms.get(term_qn)
            if found is not None:
                if ROLE_ATTRIBUTE not in (found.get("additionalAttributes") or {}):
                    result.errors.append(
                        AssetError(
                            asset=AssetRefStub(term.semantic_uri),
                            message=f"term {term.name!r}: not written: the Provisa glossary "
                            "holds a term of that name Provisa did not make",
                        )
                    )
                    return None
                stored = (found["guid"], term_qn)
        if stored is not None:
            guid = stored[0]
            fetch = await client.get(
                self._url(f"{self.glossary_term_path}/{guid}"), headers=headers
            )
            if fetch.status_code != 404 and fetch.status_code >= 400:
                # Unreadable is not gone: a create would duplicate the term, an update sent
                # blind would replace the steward's enrichment. Refused, by name.
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(term.semantic_uri),
                        message=(
                            f"term {term.name!r}: not written: the live read its steward "
                            f"enrichment is kept from failed (HTTP {fetch.status_code})"
                        ),
                    )
                )
                return None
            if fetch.status_code < 400:
                live = fetch.json()
                body = {
                    **live,
                    "name": term.name,
                    "qualifiedName": term_qn,
                    "longDescription": definition,
                    "shortDescription": _term_short_description(
                        live.get("shortDescription"), term.in_deprecation
                    ),
                    "anchor": {"glossaryGuid": glossary_guid},
                    "additionalAttributes": {
                        **(live.get("additionalAttributes") or {}),
                        ROLE_ATTRIBUTE: term.role,
                    },
                }
                update = await client.put(
                    self._url(f"{self.glossary_term_path}/{guid}"),
                    json=body,
                    headers=headers,
                )
                update.raise_for_status()
                result.bindings[term.semantic_uri] = (guid, term_qn)
                return guid
            # The bound term is gone from the catalog — a create happens instead, exactly
            # as ``_canonicalize_identity`` treats a dead entity fetch.
        body = {
            "name": term.name,
            "qualifiedName": term_qn,
            "longDescription": definition,
            "anchor": {"glossaryGuid": glossary_guid},
            "additionalAttributes": {ROLE_ATTRIBUTE: term.role},  # REQ-2141
        }
        short = _term_short_description(None, term.in_deprecation)
        if short:
            body["shortDescription"] = short
        created = await client.post(self._url(self.glossary_term_path), json=body, headers=headers)
        created.raise_for_status()
        guid = created.json()["guid"]
        result.bindings[term.semantic_uri] = (guid, term_qn)
        return guid

    async def _publish_glossary(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        snapshot: MetadataSnapshot,
        result: PublishResult,
    ) -> None:
        """Publish the term graph into the Provisa-owned glossary (REQ-1387).

        Ownership is the binding: every write goes to the Provisa container or to a term
        Provisa created there (its guid captured in ``bindings``). Glossary objects without a
        Provisa binding — other glossaries, steward-created terms — are never modified, and
        nothing is ever deleted: a term that left the snapshot stays in the catalog, exactly
        as vendor-side assets do (bindings prune separately). Last, each term's assignments to
        the published entities (REQ-1389).
        """
        departed = self._departed_terms(snapshot)
        try:
            glossary_guid = await self._ensure_glossary(client, headers, snapshot, result)
        except httpx.HTTPError as exc:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(GLOSSARY_NAME),
                    message=f"glossary: {describe_http_failure(exc)}",
                )
            )
            return
        result.published["glossary"] = 1
        glossary_qn = _glossary_qn(snapshot.org_id)
        live_terms: dict[str, dict[str, Any]] | None = {}
        if any(self._bindings.get(t.semantic_uri) is None for t in snapshot.glossary_terms):
            live_terms = await self._live_glossary_terms(client, headers, glossary_guid, result)
        term_guids: dict[int, str] = {}
        for term in snapshot.glossary_terms:
            try:
                guid = await self._upsert_term(
                    client, headers, term, glossary_guid, glossary_qn, result, live_terms
                )
            except httpx.HTTPError as exc:
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(term.semantic_uri),
                        message=f"glossary term: {describe_http_failure(exc)}",
                    )
                )
                continue
            if guid is not None:
                term_guids[term.term_id] = guid
                result.published["glossary_term"] = result.published.get("glossary_term", 0) + 1
        await self._publish_term_relations(client, headers, snapshot, term_guids, result)
        await self._publish_term_assignments(
            client, headers, snapshot, term_guids, departed, result
        )

    async def _live_glossary_terms(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        glossary_guid: str,
        result: PublishResult,
    ) -> dict[str, dict[str, Any]] | None:
        """The Provisa glossary's live terms by qualifiedName; None, reported, when they cannot
        be read."""
        response = await client.get(
            self._url(f"{self.glossary_path}/{glossary_guid}/terms"),
            params={"limit": "-1"},
            headers=headers,
        )
        if response.status_code >= 400:
            result.errors.append(
                AssetError(
                    asset=AssetRefStub(GLOSSARY_NAME),
                    message=f"glossary terms: read failed (HTTP {response.status_code})",
                )
            )
            return None
        return {t["qualifiedName"]: t for t in response.json() if t.get("qualifiedName")}

    def _assignment_path(self, term_guid: str) -> str:
        return self._url(f"{self.glossary_path}/terms/{term_guid}/assignedEntities")

    async def _publish_term_assignments(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        snapshot: MetadataSnapshot,
        term_guids: dict[int, str],
        departed: dict[str, str],
        result: PublishResult,
    ) -> None:
        """Assign each term to the entities it grounds, as Provisa's own (REQ-1389, amended).

        A Class term is assigned to its tables, a Property term to its columns, each by an
        AtlasGlossarySemanticAssignment whose ``source`` is Provisa. Provisa adds and
        withdraws only those: an assignment with any other source is a person's and stands,
        and where a person assigned the same entity Provisa adds nothing beside it. A term
        that left the snapshot keeps its catalog entry and loses only Provisa's assignments.
        """
        uris = {table.ref.fqn(): table.semantic_uri for table in snapshot.tables}
        uris.update({column.ref.fqn(): column.semantic_uri for column in snapshot.columns()})

        def _guid(uri: str) -> str | None:
            bound = result.bindings.get(uri) or self._bindings.get(uri)
            return bound[0] if bound is not None else None

        wanted: dict[str, tuple[str, set[str]]] = {
            uri: (guid, set()) for uri, guid in departed.items()
        }
        for term in snapshot.glossary_terms:
            term_guid = term_guids.get(term.term_id)
            if term_guid is None:
                continue  # its upsert failure is already reported; its assignments stand
            entities: set[str] = set()
            for ref in term.assigned_to():
                entity_guid = _guid(uris[ref.fqn()])
                if entity_guid is None:
                    result.errors.append(
                        AssetError(
                            asset=ref,
                            message=(
                                f"term {term.name!r}: {ref.fqn()} has no catalog entity, so "
                                "the term is not assigned to it"
                            ),
                        )
                    )
                    continue
                entities.add(entity_guid)
            wanted[term.semantic_uri] = (term_guid, entities)
        for uri, (term_guid, entities) in wanted.items():
            try:
                await self._sync_assignments(client, headers, term_guid, entities, result)
            except httpx.HTTPError as exc:
                message = describe_http_failure(exc)
                if isinstance(exc, httpx.HTTPStatusError):
                    # Atlas's errorCode and message are in the body; the status line alone
                    # does not say which guid or check it refused.
                    message = (
                        f"{exc.request.method} {exc.request.url.path}: HTTP "
                        f"{exc.response.status_code}: {exc.response.text[:500]}"
                    )
                result.errors.append(
                    AssetError(asset=AssetRefStub(uri), message=f"term assignments: {message}")
                )

    async def _sync_assignments(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        term_guid: str,
        entities: set[str],
        result: PublishResult,
    ) -> None:
        fetch = await client.get(
            self._url(f"{self.glossary_term_path}/{term_guid}"), headers=headers
        )
        fetch.raise_for_status()
        assigned = fetch.json().get("assignedEntities") or []
        ours = {a["guid"]: a["relationshipGuid"] for a in assigned if _is_provisa_assignment(a)}
        held = {a["guid"] for a in assigned if not _is_provisa_assignment(a)}
        add = sorted(entities - set(ours) - held)
        withdraw = sorted(guid for guid in ours if guid not in entities)
        if add:
            response = await client.post(
                self._assignment_path(term_guid),
                json=[
                    {
                        "guid": guid,
                        "relationshipAttributes": {
                            "typeName": SEMANTIC_ASSIGNMENT,
                            "attributes": ASSIGNMENT_ATTRIBUTES,
                        },
                    }
                    for guid in add
                ],
                headers=headers,
            )
            response.raise_for_status()
            result.published["term_assignment"] = result.published.get("term_assignment", 0) + len(
                add
            )
        if withdraw:
            # Atlas dissociates by relationship guid, so only the named relationships go.
            response = await client.request(
                "DELETE",
                self._assignment_path(term_guid),
                json=[{"guid": guid, "relationshipGuid": ours[guid]} for guid in withdraw],
                headers=headers,
            )
            response.raise_for_status()

    async def _publish_term_relations(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        snapshot: MetadataSnapshot,
        term_guids: dict[int, str],
        result: PublishResult,
    ) -> None:
        """Map Provisa term edges onto Atlas's native term relations (``TERM_RELATION_MAP``).

        A second pass after every term exists, because a relation names its target by guid.
        The merge is ADDITIVE: a live relation entry is never removed — a steward may
        hand-relate Provisa terms, and a list entry carries no author, so removal is the
        human's call (REQ-1389 authorship rule).
        """
        by_from: dict[int, list[Any]] = {}
        for edge in snapshot.glossary_edges:
            by_from.setdefault(edge.from_term_id, []).append(edge)
        for from_id, edges in by_from.items():
            guid = term_guids.get(from_id)
            if guid is None:
                continue  # the endpoint's failure was already reported by the upsert pass
            fetch = await client.get(
                self._url(f"{self.glossary_term_path}/{guid}"), headers=headers
            )
            if fetch.status_code >= 400:
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(f"term:{from_id}"),
                        message=f"term relation fetch failed: HTTP {fetch.status_code}",
                    )
                )
                continue
            body = dict(fetch.json())
            changed = False
            for edge in edges:
                # A rel_type outside the closed enum is a builder fault: KeyError, not a guess.
                relation = TERM_RELATION_MAP[edge.rel_type]
                to_guid = term_guids.get(edge.to_term_id)
                if to_guid is None:
                    continue
                entries = list(body.get(relation) or [])
                if any(entry.get("termGuid") == to_guid for entry in entries):
                    continue
                entries.append({"termGuid": to_guid})
                body[relation] = entries
                changed = True
            if not changed:
                continue
            try:
                update = await client.put(
                    self._url(f"{self.glossary_term_path}/{guid}"),
                    json=body,
                    headers=headers,
                )
                update.raise_for_status()
            except httpx.HTTPError as exc:
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(f"term:{from_id}"),
                        message=f"term relations: {describe_http_failure(exc)}",
                    )
                )

    async def _publish_entities(
        self, entities: list[AtlasEntity], snapshot: MetadataSnapshot
    ) -> PublishResult:
        """Send already-mapped entities.

        Split from ``publish`` so a subclass whose catalog is Atlas-shaped but differently
        typed (Atlan) replaces the mapping without restating the transport, the classification
        registration or the error reporting.
        """
        result = PublishResult(provider_name=self.provider_name)
        if not entities:
            # Nothing marked Data Product yet: an honest "0 published" — Atlas rejects an
            # empty bulk request (ATLAS-400-00-01A), which would report a transport error
            # for what is a model state.
            return result
        defs = classification_defs(snapshot)
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, event_hooks=sandbox_egress.endpoint_event_hooks()
        ) as client:
            headers = await self._headers(client)
            await self._ensure_type_system(client, headers)
            entities = await self._canonicalize_identity(client, headers, entities, result)
            if not entities:
                # Every entity was refused, each reported by name; Atlas rejects an empty bulk.
                return result
            if defs:
                try:
                    await self._register_classifications(client, defs, headers)
                except httpx.HTTPError as exc:
                    # The assets can be published without their classifications, but sending a
                    # classification the target does not know fails the entity carrying it. The
                    # governance projection is dropped and reported once, naming the reason,
                    # rather than failing every governed asset (REQ-1071).
                    result.errors.append(
                        AssetError(
                            asset=AssetRefStub("classificationDefs"),
                            message=(
                                f"classification typedefs: {describe_http_failure(exc)}. Governance signals were not "
                                "published; every asset was."
                            ),
                        )
                    )
                    for entity in entities:
                        entity.classifications = []
            response = await client.post(
                self._url(self.entity_bulk_path),
                json={"entities": [entity.payload() for entity in entities]},
                headers=headers,
            )
            if response.status_code >= 400:
                # Atlas resolves a bulk request as one unit, so a rejection is about the batch
                # rather than about one entity. Reporting it against each asset would claim
                # per-asset diagnosis the response does not contain.
                result.errors.append(
                    AssetError(
                        asset=AssetRefStub(self.entity_bulk_path),
                        message=f"HTTP {response.status_code}: {response.text[:500]}",
                    )
                )
                return result
            # REQ-1389: capture each entity's vendor-side guid so the NEXT publish can
            # rebind by stored identity instead of the laggy search index. A create resolves
            # the negative placeholder through ``guidAssignments``; a rebound update already
            # carries the live guid. A placeholder the server did not assign has no vendor
            # identity to record, so nothing is captured for it.
            assignments = response.json().get("guidAssignments") or {}
            for entity in entities:
                uri = entity.attributes.get("provisaUri")
                if not uri:
                    continue
                guid = assignments.get(entity.guid, entity.guid)
                if guid.startswith("-"):
                    continue
                result.bindings[uri] = (guid, entity.attributes["qualifiedName"])
            if self.classification_merge:
                # REQ-1389: bulk UPDATE ignores classifications — reconcile the provisa_*
                # ones by read-merge, leaving steward-attached classifications alone.
                await self._merge_classifications(client, headers, entities, result)
        for entity in entities:
            result.published[entity.kind] = result.published.get(entity.kind, 0) + 1
        return result

    async def _ensure_type_system(self, client: httpx.AsyncClient, headers: dict[str, str]) -> None:
        """Register the provisa_* entity/relationship typedefs (REQ-1388). Atlan overrides
        to a no-op: it publishes through its own built-in types."""
        await self._register_native_typedefs(client, headers)

    async def _live_identity_index(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> dict[str, tuple[str, str]]:
        """provisaUri → (guid, qualifiedName) for every live provisa_* entity (REQ-1389).

        One paged search per type rather than one lookup per entity; the URN is the
        canonical identity the rebind keys on.
        """
        index: dict[str, tuple[str, str]] = {}
        if not self.live_search:
            return index
        for type_name in (
            PROVISA_SOURCE_TYPE,
            PROVISA_TABLE_TYPE,
            PROVISA_COLUMN_TYPE,
            PROVISA_DATA_PRODUCT_TYPE,
        ):
            offset = 0
            while True:
                response = await client.post(
                    self._url(self.search_basic_path),
                    json={
                        "typeName": type_name,
                        "excludeDeletedEntities": True,
                        "attributes": ["provisaUri"],
                        "limit": 500,
                        "offset": offset,
                    },
                    headers=headers,
                )
                if response.status_code == 400 and offset == 0:
                    # The typedef did not exist before this publish — nothing live to index.
                    break
                response.raise_for_status()
                page = response.json().get("entities") or []
                for e in page:
                    attrs = e.get("attributes") or {}
                    if attrs.get("provisaUri"):
                        index[attrs["provisaUri"]] = (e["guid"], attrs["qualifiedName"])
                if len(page) < 500:
                    break
                offset += 500
        return index

    async def _canonicalize_identity(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        entities: list[AtlasEntity],
        result: PublishResult,
    ) -> list[AtlasEntity]:
        """URN-canonical upsert (REQ-1389). Two duties, both keyed on the Provisa URN:

        1. An entity Provisa published before under a different physical qualifiedName
           (re-platformed) takes the live guid, so the publish UPDATES it in place.
        2. UPDATES MERGE: Atlas's bulk createOrUpdate replaces the full attribute map
           (empirically verified — a steward's userDescription was wiped by an update),
           so every outgoing update starts from the LIVE attributes and overlays only
           what Provisa authors. Fields Provisa never populates survive verbatim.

        The entities to send. One whose live read failed is left out, reported by name: sent
        with Provisa's attributes alone it would wipe the steward's. The rest are sent.

        Atlan overrides to a no-op until its search route is verified."""
        live = await self._live_identity_index(client, headers)
        # REQ-1389: the STORED binding (captured from the bulk response of the publish that
        # created the entity) is preferred over the basic-search index, which lags behind
        # commits — an entity created moments ago may not be indexed yet, and trusting the
        # index alone would duplicate it. The search index only covers URIs with no binding.
        for uri, (vendor_ref, physical_key) in self._bindings.items():
            live[uri] = (vendor_ref, physical_key)
        if not live:
            return entities
        rebind_to_live_identities(entities, live)
        sent: list[AtlasEntity] = []
        refused: dict[str, str] = {}  # a refused entity's outgoing guid -> its live guid
        for entity in entities:
            uri = entity.attributes.get("provisaUri")
            if not uri or uri not in live:
                sent.append(entity)
                continue
            guid = live[uri][0]
            fetch = await client.get(
                self._url(f"{self.entity_guid_path}/{guid}"),
                params={"ignoreRelationships": "true"},
                headers=headers,
            )
            if fetch.status_code == 404:
                sent.append(entity)  # gone from the catalog: nothing live to preserve
                continue
            if fetch.status_code >= 400:
                result.errors.append(
                    AssetError(
                        asset=entity.asset or AssetRefStub(uri),
                        message=(
                            f"{entity.kind} {entity.attributes['qualifiedName']}: not written: "
                            "the live read its steward attributes are kept from failed "
                            f"(HTTP {fetch.status_code})"
                        ),
                    )
                )
                # It stands in the catalog: what the bulk still sends refers to it there.
                refused[entity.guid] = guid
                continue
            live_entity = fetch.json().get("entity", {})
            live_attributes = live_entity.get("attributes") or {}
            entity.attributes = {**live_attributes, **entity.attributes}
            # REQ-2261: the update replaces the custom-attribute map too; a steward's keys stand.
            # REQ-2294: the previous URIs are Provisa's, so one it no longer sends goes.
            entity.custom_attributes = {
                **{
                    k: v
                    for k, v in (live_entity.get("customAttributes") or {}).items()
                    if not k.startswith(f"{PREVIOUS_URI_ATTRIBUTE}_")
                },
                **entity.custom_attributes,
            }
            sent.append(entity)
        remap_references(sent, refused)
        return sent

    async def health(self) -> None:
        # A freshly-started Atlas can reset a connection moments after its own Docker
        # healthcheck passes (Tomcat still settling under QEMU emulation) — retry
        # transport-level failures a few times before treating the service as down.
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, event_hooks=sandbox_egress.endpoint_event_hooks()
        ) as client:
            headers = await self._headers(client)
            response = await self._get_with_retry(client, headers)
        response.raise_for_status()

    async def _get_with_retry(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> httpx.Response:
        for attempt in range(5):
            try:
                return await client.get(self._url(self.health_path), headers=headers)
            except httpx.TransportError:
                if attempt == 4:
                    raise
                await asyncio.sleep(2 * (attempt + 1))
        raise AssertionError("unreachable")
