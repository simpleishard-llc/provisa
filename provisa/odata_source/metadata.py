# Copyright (c) 2026 Kenneth Stott
# Canary: 889229cb-614c-4279-a037-e26459d04679
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OData service's $metadata (CSDL XML), read as the catalog the URI interpreter offers
from (REQ-2192). A V4 document is read here; a V2 document (EDMX 1.0) by
provisa/odata_source/metadata_v2.py into the same catalog.

What is read: each entity type's properties with their Edm types and nullability, its key, its
navigation properties with their referential constraints and partners; each entity set with its
entity type and navigation property bindings; and the Capabilities vocabulary
(Org.OData.Capabilities.V1) a capability setting starts from -- FilterRestrictions (Filterable,
NonFilterableProperties), TopSupported and SkipSupported -- annotated inline on an entity set or
the container, or in an Annotations element targeting one. A document of an OData version
neither reader serves (V3) is refused by name; so is one that is not CSDL.
"""

# Requirements: REQ-2192
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: The CSDL V4 namespaces.
EDMX = "http://docs.oasis-open.org/odata/ns/edmx"
EDM = "http://docs.oasis-open.org/odata/ns/edm"
#: The Capabilities vocabulary's namespace.
CAPABILITIES = "Org.OData.Capabilities.V1"
#: The OData versions this reader serves.
V4_VERSIONS = ("4.0", "4.01")


class MetadataRefused(ValueError):
    """A $metadata document this reader cannot read, by name."""


class VersionRefused(MetadataRefused):
    """A CSDL document of an OData version this reader does not serve."""


@dataclass(frozen=True)
class Property:
    name: str
    type: str  # its Edm type (Edm.Int32), or a qualified complex/enum type, or Collection(...)
    nullable: bool


@dataclass(frozen=True)
class NavigationProperty:
    name: str
    target_type: str  # the qualified entity type it reaches
    collection: bool
    partner: str | None
    #: The referential constraint's column pairs: (this type's property, the target's property).
    constraint: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class EntityType:
    name: str  # qualified: Namespace.Name
    key: tuple[str, ...]
    properties: tuple[Property, ...]
    navigation: tuple[NavigationProperty, ...]

    def property(self, name: str) -> Property | None:
        return next((p for p in self.properties if p.name == name), None)

    def nav(self, name: str) -> NavigationProperty | None:
        return next((n for n in self.navigation if n.name == name), None)


@dataclass(frozen=True)
class Capabilities:
    """What a set's annotations declare; None where they are silent."""

    filterable: bool | None = None
    non_filterable: tuple[str, ...] | None = None
    top_supported: bool | None = None
    skip_supported: bool | None = None
    #: Whether the set takes an insert, an update and a delete: SAP's V2 attributes
    #: (sap:creatable, sap:updatable, sap:deletable; metadata_v2.py).
    insertable: bool | None = None
    updatable: bool | None = None
    deletable: bool | None = None


@dataclass(frozen=True)
class EntitySet:
    name: str
    entity_type: str  # qualified
    #: Navigation property path -> the entity set it is bound to.
    bindings: dict[str, str] = field(default_factory=dict)
    capabilities: Capabilities = Capabilities()


@dataclass(frozen=True)
class Metadata:
    version: str  # V4: the Edmx Version (4.0, 4.01); V2: the DataServiceVersion (1.0, 2.0)
    container: str  # qualified: Namespace.Name
    entity_types: dict[str, EntityType]
    entity_sets: dict[str, EntitySet]
    #: Each schema alias -> its namespace.
    aliases: dict[str, str]

    @property
    def v2(self) -> bool:
        """Whether the service speaks OData V2 (its requests and responses differ from V4's)."""
        return self.version not in V4_VERSIONS

    def qualified(self, name: str) -> str:
        """``name`` with an alias prefix replaced by the namespace it stands for."""
        prefix, _, rest = name.rpartition(".")
        return f"{self.aliases[prefix]}.{rest}" if prefix in self.aliases else name

    def entity_type(self, name: str) -> EntityType:
        found = self.entity_types.get(self.qualified(name))
        if found is None:
            raise MetadataRefused(f"$metadata declares no entity type {name}")
        return found

    def set_of_type(self, type_name: str) -> str | None:
        """The one entity set of ``type_name``; None when there is none or more than one."""
        wanted = self.qualified(type_name)
        sets = [s.name for s in self.entity_sets.values() if s.entity_type == wanted]
        return sets[0] if len(sets) == 1 else None

    def nav_target(self, entity_set: EntitySet, nav: NavigationProperty) -> str | None:
        """The entity set ``nav`` of ``entity_set`` reaches: its binding, else the one set of
        its type."""
        return entity_set.bindings.get(nav.name) or self.set_of_type(nav.target_type)


def _q(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


def attr(node: Any, name: str) -> str:  # an Element
    """An attribute CSDL requires of ``node``; refused by name when it is missing."""
    found = node.get(name)
    if found is None:
        raise MetadataRefused(
            f"$metadata: a {node.tag.rsplit('}', 1)[-1]} element has no {name} attribute"
        )
    return found


def _bool_annotation(node: Any) -> bool:  # an Annotation or PropertyValue element
    """A Boolean annotation's value: CSDL's Bool attribute, true when the element gives none (a
    Boolean term applied with no value is true)."""
    text = node.get("Bool")
    return text is None or text.strip().lower() == "true"


def _collection_type(text: str) -> tuple[bool, str]:
    if text.startswith("Collection(") and text.endswith(")"):
        return True, text[len("Collection(") : -1]
    return False, text


def _entity_type(namespace: str, node) -> EntityType:  # an Element
    key_node = node.find(_q(EDM, "Key"))
    key = (
        tuple(attr(r, "Name") for r in key_node.findall(_q(EDM, "PropertyRef")))
        if key_node is not None
        else ()
    )
    properties = tuple(
        # CSDL: a property is nullable unless it says Nullable="false".
        Property(attr(p, "Name"), attr(p, "Type"), p.get("Nullable") != "false")
        for p in node.findall(_q(EDM, "Property"))
    )
    navigation = []
    for n in node.findall(_q(EDM, "NavigationProperty")):
        collection, target = _collection_type(attr(n, "Type"))
        constraint = tuple(
            (attr(c, "Property"), attr(c, "ReferencedProperty"))
            for c in n.findall(_q(EDM, "ReferentialConstraint"))
        )
        navigation.append(
            NavigationProperty(attr(n, "Name"), target, collection, n.get("Partner"), constraint)
        )
    return EntityType(f"{namespace}.{node.get('Name')}", key, properties, tuple(navigation))


def _term(term: str, aliases: dict[str, str]) -> str:
    prefix, _, name = term.rpartition(".")
    return f"{aliases.get(prefix, prefix)}.{name}"


def _property_paths(record) -> tuple[str, ...]:  # a Collection element
    return tuple(p.text.strip() for p in record.iter(_q(EDM, "PropertyPath")) if p.text)


def _capabilities(annotations: list, aliases: dict[str, str], base: Capabilities) -> Capabilities:
    found = {
        "filterable": base.filterable,
        "non_filterable": base.non_filterable,
        "top_supported": base.top_supported,
        "skip_supported": base.skip_supported,
    }
    for a in annotations:
        term = _term(attr(a, "Term"), aliases)
        if term == f"{CAPABILITIES}.TopSupported":
            found["top_supported"] = _bool_annotation(a)
        elif term == f"{CAPABILITIES}.SkipSupported":
            found["skip_supported"] = _bool_annotation(a)
        elif term == f"{CAPABILITIES}.FilterRestrictions":
            record = a.find(_q(EDM, "Record"))
            if record is None:
                continue
            for value in record.findall(_q(EDM, "PropertyValue")):
                prop = attr(value, "Property")
                if prop == "Filterable":
                    found["filterable"] = _bool_annotation(value)
                elif prop == "NonFilterableProperties":
                    found["non_filterable"] = _property_paths(value)
    return Capabilities(**found)


def parse(text: str | bytes) -> Metadata:
    """The service's catalog from its $metadata document; refused by name when it is not CSDL
    of an OData version this reader serves."""
    from defusedxml import ElementTree

    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as refused:
        raise MetadataRefused(f"$metadata is not XML: {refused}") from refused
    if root.tag == "{http://schemas.microsoft.com/ado/2007/06/edmx}Edmx":
        from provisa.odata_source.metadata_v2 import parse_v2

        return parse_v2(root)
    if root.tag != _q(EDMX, "Edmx"):
        raise MetadataRefused(f"$metadata is not an OData CSDL document (its root is {root.tag})")
    version = root.get("Version", "")
    if version not in V4_VERSIONS:
        raise VersionRefused(f"$metadata is OData {version!r}; the OData source serves V2 and V4")
    aliases: dict[str, str] = {}
    for include in root.iter(_q(EDMX, "Include")):
        alias = include.get("Alias")
        if alias is not None:
            aliases[alias] = attr(include, "Namespace")
    schemas = list(root.iter(_q(EDM, "Schema")))
    for schema in schemas:
        alias = schema.get("Alias")
        if alias is not None:
            aliases[alias] = attr(schema, "Namespace")
    entity_types: dict[str, EntityType] = {}
    container_node = None
    container_ns = ""
    external: dict[str, list] = {}  # target -> its Annotation elements
    for schema in schemas:
        namespace = attr(schema, "Namespace")
        for node in schema.findall(_q(EDM, "EntityType")):
            et = _entity_type(namespace, node)
            entity_types[et.name] = et
        for node in schema.findall(_q(EDM, "EntityContainer")):
            container_node, container_ns = node, namespace
        for group in schema.findall(_q(EDM, "Annotations")):
            external.setdefault(attr(group, "Target"), []).extend(
                group.findall(_q(EDM, "Annotation"))
            )
    # Base types: an entity type inherits its base type's key and properties.
    entity_types = inherited(schemas, EDM, entity_types, aliases)
    if container_node is None:
        raise MetadataRefused("$metadata declares no entity container")
    container = f"{container_ns}.{container_node.get('Name')}"
    alias_of = {ns: a for a, ns in aliases.items()}

    def _targets(name: str) -> list[str]:
        out = [name]
        if container_ns in alias_of:
            out.append(f"{alias_of[container_ns]}.{name.split('.', 1)[1]}")
        return out

    container_caps = _capabilities(
        container_node.findall(_q(EDM, "Annotation"))
        + [a for t in _targets(container) for a in external.get(t, [])],
        aliases,
        Capabilities(),
    )
    entity_sets: dict[str, EntitySet] = {}
    for node in container_node.findall(_q(EDM, "EntitySet")):
        name = attr(node, "Name")
        type_name = attr(node, "EntityType")
        prefix, _, rest = type_name.rpartition(".")
        qualified = f"{aliases.get(prefix, prefix)}.{rest}"
        bindings = {
            attr(b, "Path"): attr(b, "Target").rsplit("/", 1)[-1]
            for b in node.findall(_q(EDM, "NavigationPropertyBinding"))
        }
        annotations = node.findall(_q(EDM, "Annotation")) + [
            a for t in _targets(f"{container}/{name}") for a in external.get(t, [])
        ]
        entity_sets[name] = EntitySet(
            name, qualified, bindings, _capabilities(annotations, aliases, container_caps)
        )
    return Metadata(version, container, entity_types, entity_sets, aliases)


def base_types(schemas: list, edm: str, aliases: dict[str, str]) -> dict[str, str]:
    """Each entity type that names a base type -> that base type, qualified; ``edm`` is the
    CSDL namespace the schemas are in."""
    base_of: dict[str, str] = {}
    for schema in schemas:
        namespace = attr(schema, "Namespace")
        for node in schema.findall(_q(edm, "EntityType")):
            base = node.get("BaseType")
            if base is not None:
                prefix, _, rest = base.rpartition(".")
                base_of[f"{namespace}.{node.get('Name')}"] = f"{aliases.get(prefix, prefix)}.{rest}"
    return base_of


def inherited(
    schemas: list, edm: str, entity_types: dict[str, EntityType], aliases: dict[str, str]
) -> dict[str, EntityType]:
    """``entity_types`` each with its base type's key, properties and navigation properties
    (V4 and V2 alike; ``edm`` is the CSDL namespace the schemas are in)."""
    base_of = base_types(schemas, edm, aliases)

    def _resolved(name: str, seen: frozenset[str]) -> EntityType:
        et = entity_types[name]
        base = base_of.get(name)
        if base is None:
            return et
        if base in seen or base not in entity_types:
            raise MetadataRefused(f"entity type {name}: its base type {base} is not declared")
        parent = _resolved(base, seen | {name})
        return EntityType(
            et.name,
            et.key or parent.key,
            parent.properties + et.properties,
            parent.navigation + et.navigation,
        )

    return {name: _resolved(name, frozenset()) for name in entity_types}
