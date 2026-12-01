# Copyright (c) 2026 Kenneth Stott
# Canary: 365ff7d0-9f5f-4882-bb69-e411b359f956
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OData V2 service's $metadata (EDMX 1.0 with CSDL 1.0-2.0), read into the same catalog a
V4 document gives (provisa/odata_source/metadata.py; REQ-2192).

What V2 states differently, and how it is read:

- The OData version is the DataServices element's ``m:DataServiceVersion``: 1.0 and 2.0 are
  served; any other (3.0) is refused by name, as is a document that states none.
- A navigation property names an Association and its two roles instead of a type: its target
  type is the type of the ``ToRole`` end, a collection when that end's multiplicity is ``*``. The
  Association's referential constraint gives the column pair; it is put on the dependent side's
  navigation property, and each side names the other as its partner, as V4 states them, so a
  relationship reads the same from either version.
- An entity set's navigation bindings come from the AssociationSets: the entity set at the far
  end of each of its navigation properties' associations.
- Capabilities come from SAP's annotations (``sap:`` attributes): a property with
  ``sap:filterable="false"`` is not filterable, and an entity set with ``sap:pageable="false"``
  takes neither ``$top`` nor ``$skip``. Where they are silent the defaults hold, as in V4. An
  entity set's ``sap:creatable``, ``sap:updatable`` and ``sap:deletable`` are read as stated, None
  where silent; what a silent one means is the source's (provisa/odata_source/code_source.py).
- The entity sets are those of the container marked ``m:IsDefaultEntityContainer``, or of the
  one container when there is one; a document with several and none marked is refused by name.
"""

# Requirements: REQ-2192
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from provisa.odata_source.metadata import (
    Capabilities,
    EntitySet,
    EntityType,
    Metadata,
    MetadataRefused,
    NavigationProperty,
    Property,
    VersionRefused,
    attr,
    base_types,
    inherited,
)

#: The EDMX 1.0 namespace V2 (and V1, V3) documents are wrapped in.
EDMX_V1 = "http://schemas.microsoft.com/ado/2007/06/edmx"
#: The data services metadata namespace (``m:``).
METADATA_NS = "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"
#: SAP's annotation namespace (``sap:``).
SAP = "http://www.sap.com/Protocols/SAPData"
#: The CSDL namespaces a V1 or V2 document's schemas are in (CSDL 1.0, 1.1, 1.2 and 2.0).
EDM_V2 = (
    "http://schemas.microsoft.com/ado/2006/04/edm",
    "http://schemas.microsoft.com/ado/2007/05/edm",
    "http://schemas.microsoft.com/ado/2008/01/edm",
    "http://schemas.microsoft.com/ado/2008/09/edm",
)
#: The OData versions (DataServiceVersion) this reader serves.
V2_VERSIONS = ("1.0", "2.0")


def _q(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


@dataclass(frozen=True)
class _End:
    type: str  # qualified
    many: bool


@dataclass(frozen=True)
class _Association:
    ends: dict[str, _End]  # role -> its end
    #: The constraint: (principal role, dependent role, its (principal, dependent) column pairs).
    constraint: tuple[str, str, tuple[tuple[str, str], ...]] | None


def _qualified(name: str, aliases: dict[str, str]) -> str:
    prefix, _, rest = name.rpartition(".")
    return f"{aliases.get(prefix, prefix)}.{rest}"


def _association(node: Any, edm: str, aliases: dict[str, str]) -> _Association:
    ends = {
        attr(e, "Role"): _End(_qualified(attr(e, "Type"), aliases), attr(e, "Multiplicity") == "*")
        for e in node.findall(_q(edm, "End"))
    }
    found = node.find(_q(edm, "ReferentialConstraint"))
    if found is None:
        return _Association(ends, None)
    principal = found.find(_q(edm, "Principal"))
    dependent = found.find(_q(edm, "Dependent"))
    if principal is None or dependent is None:
        raise MetadataRefused(
            f"$metadata: association {attr(node, 'Name')}'s referential constraint lacks its "
            "Principal or Dependent"
        )
    p_refs = [attr(r, "Name") for r in principal.findall(_q(edm, "PropertyRef"))]
    d_refs = [attr(r, "Name") for r in dependent.findall(_q(edm, "PropertyRef"))]
    if len(p_refs) != len(d_refs):
        raise MetadataRefused(
            f"$metadata: association {attr(node, 'Name')}'s referential constraint pairs "
            f"{len(p_refs)} principal properties with {len(d_refs)} dependent ones"
        )
    return _Association(
        ends,
        (attr(principal, "Role"), attr(dependent, "Role"), tuple(zip(p_refs, d_refs, strict=True))),
    )


def _navigation(
    node: Any, edm: str, aliases: dict[str, str], associations: dict[str, _Association]
) -> NavigationProperty:
    name = attr(node, "Name")
    relationship = _qualified(attr(node, "Relationship"), aliases)
    association = associations.get(relationship)
    if association is None:
        raise MetadataRefused(f"$metadata: navigation property {name} names no association")
    from_role, to_role = attr(node, "FromRole"), attr(node, "ToRole")
    to_end = association.ends.get(to_role)
    if to_end is None or from_role not in association.ends:
        raise MetadataRefused(
            f"$metadata: navigation property {name}'s roles are not those of {relationship}"
        )
    constraint: tuple[tuple[str, str], ...] = ()
    if association.constraint is not None:
        principal, dependent, pairs = association.constraint
        if from_role == dependent and to_role == principal:
            constraint = tuple((d, p) for p, d in pairs)
    return NavigationProperty(name, to_end.type, to_end.many, None, constraint)


def _entity_type(
    namespace: str, node: Any, edm: str, aliases: dict[str, str], associations: dict
) -> tuple[EntityType, dict[str, tuple[str, str, str]], tuple[str, ...]]:
    """The entity type, each navigation property's (association, from role, to role), and the
    properties ``sap:filterable="false"`` marks."""
    key_node = node.find(_q(edm, "Key"))
    key = (
        tuple(attr(r, "Name") for r in key_node.findall(_q(edm, "PropertyRef")))
        if key_node is not None
        else ()
    )
    props = node.findall(_q(edm, "Property"))
    properties = tuple(
        # CSDL: a property is nullable unless it says Nullable="false".
        Property(attr(p, "Name"), attr(p, "Type"), p.get("Nullable") != "false")
        for p in props
    )
    non_filterable = tuple(
        attr(p, "Name") for p in props if p.get(_q(SAP, "filterable")) == "false"
    )
    navs = node.findall(_q(edm, "NavigationProperty"))
    roles = {
        attr(n, "Name"): (
            _qualified(attr(n, "Relationship"), aliases),
            attr(n, "FromRole"),
            attr(n, "ToRole"),
        )
        for n in navs
    }
    navigation = tuple(_navigation(n, edm, aliases, associations) for n in navs)
    return (
        EntityType(f"{namespace}.{attr(node, 'Name')}", key, properties, navigation),
        roles,
        non_filterable,
    )


def _with_partners(
    entity_types: dict[str, EntityType], roles: dict[str, dict[str, tuple[str, str, str]]]
) -> dict[str, EntityType]:
    """Each navigation property with its partner: the far type's navigation property over the
    same association with the roles reversed."""
    out = {}
    for name, et in entity_types.items():
        navigation = []
        for nav in et.navigation:
            association, from_role, to_role = roles[name][nav.name]
            partner = next(
                (
                    other
                    for other, (a, f, t) in roles.get(nav.target_type, {}).items()
                    if a == association and f == to_role and t == from_role
                ),
                None,  # V2, as V4: a navigation property need not have one
            )
            navigation.append(
                NavigationProperty(
                    nav.name, nav.target_type, nav.collection, partner, nav.constraint
                )
            )
        out[name] = EntityType(et.name, et.key, et.properties, tuple(navigation))
    return out


def _container(schemas: list[tuple[str, Any]], edm: str) -> tuple[str, Any]:
    found = [
        (namespace, c) for namespace, s in schemas for c in s.findall(_q(edm, "EntityContainer"))
    ]
    if not found:
        raise MetadataRefused("$metadata declares no entity container")
    if len(found) == 1:
        return found[0]
    default = [
        (n, c) for n, c in found if c.get(_q(METADATA_NS, "IsDefaultEntityContainer")) == "true"
    ]
    if len(default) != 1:
        raise MetadataRefused(
            f"$metadata declares {len(found)} entity containers and does not mark one "
            "m:IsDefaultEntityContainer"
        )
    return default[0]


def _sap_flag(node: Any, name: str) -> bool | None:
    """An entity set's ``sap:<name>`` attribute: True or False as it states, None when silent."""
    stated = node.get(_q(SAP, name))
    return None if stated is None else stated == "true"


def parse_v2(root: Any) -> Metadata:
    """The catalog of a V2 $metadata document whose root element is ``root`` (see the module's
    docstring)."""
    services = root.find(_q(EDMX_V1, "DataServices"))
    if services is None:
        raise MetadataRefused("$metadata: the Edmx element has no DataServices")
    version = services.get(_q(METADATA_NS, "DataServiceVersion"))
    if version is None:
        raise VersionRefused("$metadata states no m:DataServiceVersion on its DataServices")
    if version not in V2_VERSIONS:
        raise VersionRefused(
            f"$metadata is OData V{version}; the OData source serves V2 (1.0, 2.0) and V4"
        )
    edm_found = {child.tag.rsplit("}", 1)[0][1:] for child in services}
    edm_found &= set(EDM_V2)
    if len(edm_found) != 1:
        raise MetadataRefused("$metadata: its DataServices holds no CSDL 1.0-2.0 schema")
    (edm,) = edm_found
    schemas = [(attr(s, "Namespace"), s) for s in services.findall(_q(edm, "Schema"))]
    aliases = {s.get("Alias"): namespace for namespace, s in schemas if s.get("Alias") is not None}
    associations = {
        f"{namespace}.{attr(a, 'Name')}": _association(a, edm, aliases)
        for namespace, s in schemas
        for a in s.findall(_q(edm, "Association"))
    }
    entity_types: dict[str, EntityType] = {}
    roles: dict[str, dict[str, tuple[str, str, str]]] = {}
    non_filterable: dict[str, tuple[str, ...]] = {}
    for namespace, s in schemas:
        for node in s.findall(_q(edm, "EntityType")):
            et, its_roles, its_non_filterable = _entity_type(
                namespace, node, edm, aliases, associations
            )
            entity_types[et.name] = et
            roles[et.name] = its_roles
            non_filterable[et.name] = its_non_filterable
    entity_types = _with_partners(entity_types, roles)
    schema_nodes = [s for _, s in schemas]
    entity_types = inherited(schema_nodes, edm, entity_types, aliases)
    # A derived type's properties include its base types', and so do the ones SAP marks.
    base_of = base_types(schema_nodes, edm, aliases)
    own = dict(non_filterable)
    for name in non_filterable:
        base = base_of.get(name)
        while base is not None:  # inherited() refused a cycle or an undeclared base above
            non_filterable[name] = own[base] + non_filterable[name]
            base = base_of.get(base)
    container_ns, container_node = _container(schemas, edm)
    container = f"{container_ns}.{attr(container_node, 'Name')}"
    # Each association's role -> the entity set at that end, by association set.
    set_at: dict[tuple[str, str], str] = {}
    for a_set in container_node.findall(_q(edm, "AssociationSet")):
        association = _qualified(attr(a_set, "Association"), aliases)
        for end in a_set.findall(_q(edm, "End")):
            set_at[(association, attr(end, "Role"))] = attr(end, "EntitySet")
    entity_sets: dict[str, EntitySet] = {}
    for node in container_node.findall(_q(edm, "EntitySet")):
        name = attr(node, "Name")
        type_name = _qualified(attr(node, "EntityType"), aliases)
        bindings = {
            nav: set_at[(association, to_role)]
            for nav, (association, _, to_role) in roles.get(type_name, {}).items()
            if (association, to_role) in set_at
        }
        pageable = node.get(_q(SAP, "pageable")) != "false"
        own_non_filterable = non_filterable.get(type_name, ())
        capabilities = Capabilities(
            non_filterable=own_non_filterable or None,
            top_supported=None if pageable else False,
            skip_supported=None if pageable else False,
            insertable=_sap_flag(node, "creatable"),
            updatable=_sap_flag(node, "updatable"),
            deletable=_sap_flag(node, "deletable"),
        )
        entity_sets[name] = EntitySet(name, type_name, bindings, capabilities)
    return Metadata(version, container, entity_types, entity_sets, aliases)
