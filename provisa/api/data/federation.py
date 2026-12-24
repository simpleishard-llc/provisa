# Copyright (c) 2026 Kenneth Stott
# Canary: d4ff0394-3b79-4f6e-8f99-4f9b10c247ab
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Provisa as an Apollo Federation v2 subgraph (REQ-259), served on /data/graphql.

Two roles are at work, and they are never confused:

* the org's ``federation.sdl_role`` is whose schema the subgraph publishes (``_service``), so a
  router plans against one stable schema. No request runs as it for being declared here: its
  schema and names are read, its row filters and masks never.
* the caller's role governs every request. The router forwards its caller's ``Authorization``
  header, the request is authenticated as that user as any other is, and what it asks --
  ``_entities`` or a plain root field -- is read through the same governed path as any other read
  of that user (``endpoint._handle_query``).

A router asks by the published schema, so a request can name what its caller cannot see. Such a
request is refused by the caller's own schema; :func:`routed_read` then reads it as the router
wrote it: what the caller's schema does not hold is taken out, the rest is validated against the
caller's own schema and run, and each part taken out is answered null (:class:`Hidden`). Only
selections are taken out. A condition, an order or any other argument naming what the caller
cannot see is refused, as it is outside the router.

``_entities`` is not read with a query of its own. Each batch of representations of one type is
rewritten into an ordinary query of that type's table, filtered to the representations' keys and
selecting what the router asked of the type. A representation whose row, type or key the caller
cannot see resolves to null.
"""

# Requirements: REQ-259

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from graphql import (
    ArgumentNode,
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLIncludeDirective,
    GraphQLInputObjectType,
    GraphQLObjectType,
    GraphQLSchema,
    GraphQLSkipDirective,
    InlineFragmentNode,
    IntValueNode,
    ListValueNode,
    NameNode,
    ObjectFieldNode,
    ObjectValueNode,
    OperationDefinitionNode,
    OperationType,
    SelectionNode,
    SelectionSetNode,
    VariableDefinitionNode,
    VariableNode,
    get_directive_values,
    get_named_type,
    parse,
    parse_type,
    validate,
    value_from_ast_untyped,
    visit,
    Visitor,
)

from provisa.api.errors import ApiError
from provisa.compiler.federation import build_federation_schema, generate_federation_sdl
from provisa.compiler.parser import (
    GraphQLValidationError,
    coerce_variable_defaults,
    parse_query,
)
from provisa.core.models import FederationConfig
from provisa.security.rights import ListedOnly, MissingDomainCapability

#: How the caller's own schema refuses a document naming what the caller cannot see.
UNSEEN = (GraphQLValidationError, MissingDomainCapability, ListedOnly)

ENTITIES = "_entities"
SERVICE = "_service"


def subgraph(state: Any) -> FederationConfig:
    """The bound org's subgraph: its own ``federation`` setting (org_settings) where it has one,
    which replaces the config file's as every org-owned key does (REQ-1349)."""
    overrides = state.settings_overrides
    if "federation" in overrides:
        return FederationConfig.model_validate(overrides["federation"])
    if state.config is None:
        # A first start with no config file yet: nothing declares a subgraph.
        return FederationConfig()
    return state.config.federation


@dataclass(frozen=True)
class EntityType:
    """A type the subgraph resolves by key: its table's list field and its designated primary
    key, as the type's field names."""

    type_name: str
    root_field: str
    keys: tuple[str, ...]


def entity_types(schema: GraphQLSchema, ctx: Any) -> dict[str, EntityType]:
    """Each table of the role's surface with a designated primary key (REQ-393) whose key fields
    the role sees, by type name. A table whose key the role cannot see is not an entity of it."""
    found: dict[str, EntityType] = {}
    for field_name, meta in ctx.tables.items():
        if field_name != meta.field_name or meta.type_name in found:
            continue  # another root field of the same table (an alias of it)
        designated = ctx.pk_columns.get(meta.table_id)
        gql_type = schema.type_map.get(meta.type_name)
        if not designated or not isinstance(gql_type, GraphQLObjectType):
            continue
        keys = tuple(ctx.physical_to_gql.get((meta.table_id, col)) for col in designated)
        if all(k is not None and k in gql_type.fields for k in keys):
            found[meta.type_name] = EntityType(meta.type_name, field_name, keys)  # type: ignore[arg-type]
    return found


# (org, role) -> that role's entity types, for the very surface they were read from.
_reader_types: dict[tuple[str | None, str], tuple[Any, dict[str, EntityType]]] = {}


@dataclass(frozen=True)
class Reader:
    """Whose rights a request runs under: the caller's own surface and the entity types it holds."""

    surface: Any
    types: dict[str, EntityType]


def reader(surface: Any, org_id: str | None, role_id: str) -> Reader:
    kept = _reader_types.get((org_id, role_id))
    if kept is None or kept[0] is not surface:
        kept = (surface, entity_types(surface.schema, surface.context))
        _reader_types[(org_id, role_id)] = kept
    return Reader(surface, kept[1])


@dataclass
class Federated:
    """The declared role's surface, as a subgraph: its schema with ``_service`` and
    ``_entities``, its SDL with ``@key`` on each entity type, and its entity types."""

    surface: Any
    schema: GraphQLSchema
    sdl: str
    types: dict[str, EntityType]


# (org, role) -> the federated form of that role's surface. A surface is replaced whole at each
# build (role_surface.install_surface), so a kept form is reused only for the very surface it was
# made from.
_federated: dict[tuple[str | None, str], Federated] = {}


def federated(surface: Any, org_id: str | None, role_id: str) -> Federated:
    kept = _federated.get((org_id, role_id))
    if kept is not None and kept.surface is surface:
        return kept
    base = surface.schema
    types = entity_types(base, surface.context)
    tables = [{"id": i, "_type_name": t.type_name} for i, t in enumerate(types.values())]
    keys = {i: list(t.keys) for i, t in enumerate(types.values())}
    made = Federated(
        surface,
        build_federation_schema(base, tables, keys),
        generate_federation_sdl(base, {t.type_name: " ".join(t.keys) for t in types.values()}),
        types,
    )
    _federated[(org_id, role_id)] = made
    return made


# -- what the caller cannot see of a selection ------------------------------------------------------


@dataclass
class Hidden:
    """What was taken out of a selection because the caller's schema does not hold it, by response
    key: ``keys`` here, ``within`` below a field that stays. ``emptied``: nothing of the selection
    stayed, so it was read as a ``__typename`` nobody asked for."""

    keys: list[str] = field(default_factory=list)
    within: dict[str, Hidden] = field(default_factory=dict)
    emptied: bool = False

    def __bool__(self) -> bool:
        return bool(self.keys or self.within or self.emptied)

    def filled(self, value: Any) -> Any:
        """``value``, the governed answer of the selection, with a null for each part taken out."""
        if isinstance(value, list):
            return [self.filled(v) for v in value]
        if value is None:
            return None
        out = {
            k: self.within[k].filled(v) if k in self.within else v
            for k, v in value.items()
            if not (self.emptied and k == "__typename")
        }
        return {**out, **dict.fromkeys(self.keys)}


def _key(node: FieldNode) -> str:
    return node.alias.value if node.alias else node.name.value


class _Seen:
    """Takes out of a router's selections what the caller's schema does not hold. The selections
    returned are plain fields: fragments are expanded and @skip/@include decided, for the
    compiler reads fields alone."""

    def __init__(
        self, surface: Any, fragments: dict[str, FragmentDefinitionNode], variables: dict
    ) -> None:
        self._schema = surface.schema
        self._row_types = {meta.type_name for meta in surface.context.tables.values()}
        self._fragments = fragments
        self._variables = variables

    def _included(self, node: SelectionNode) -> bool:
        skip = get_directive_values(GraphQLSkipDirective, node, self._variables)
        include = get_directive_values(GraphQLIncludeDirective, node, self._variables)
        return not (skip and skip["if"]) and (include is None or include["if"])

    def _fields(self, selections: Any, found: dict[str, list[FieldNode]]) -> None:
        for sel in selections:
            if not self._included(sel):
                continue
            if isinstance(sel, FragmentSpreadNode):
                self._fields(self._fragments[sel.name.value].selection_set.selections, found)
            elif isinstance(sel, InlineFragmentNode):
                self._fields(sel.selection_set.selections, found)
            else:
                assert isinstance(sel, FieldNode)
                found.setdefault(_key(sel), []).append(sel)

    def of(self, selections: Any, own_type: GraphQLObjectType) -> tuple[list[FieldNode], Hidden]:
        """The fields of ``selections`` the caller's ``own_type`` holds, and what it does not."""
        asked: dict[str, list[FieldNode]] = {}
        self._fields(selections, asked)
        kept: list[FieldNode] = []
        hidden = Hidden()
        for key, nodes in asked.items():
            node = nodes[0]
            if node.name.value == "__typename":
                kept.append(_plain(node, None))
                continue
            own = own_type.fields.get(node.name.value)
            if own is None:
                hidden.keys.append(key)
                continue
            if node.selection_set is None:
                kept.append(_plain(node, None))
                continue
            below = get_named_type(own.type)
            if not isinstance(below, GraphQLObjectType):
                hidden.keys.append(key)  # a value to the caller, an object to the published schema
                continue
            inner, unseen = self.of(
                [s for n in nodes if n.selection_set for s in n.selection_set.selections], below
            )
            if not inner:
                if below.name not in self._row_types:
                    hidden.keys.append(key)
                    continue
                # Its rows are the caller's to know of, only nothing asked of them is.
                inner = [_field("__typename")]
                unseen.emptied = True
            if unseen:
                hidden.within[key] = unseen
            kept.append(_plain(node, SelectionSetNode(selections=tuple(inner))))
        return kept, hidden


def _plain(node: FieldNode, selection_set: SelectionSetNode | None) -> FieldNode:
    """``node`` with ``selection_set``, its @skip/@include decided and dropped."""
    return FieldNode(
        alias=node.alias,
        name=node.name,
        arguments=node.arguments,
        directives=tuple(
            d for d in node.directives or () if d.name.value not in ("skip", "include")
        ),
        selection_set=selection_set,
    )


def _refuse_redirected(body: dict) -> None:
    if "redirect" in body or "redirects" in body:
        raise ApiError(
            413,
            "data.entities_redirected",
            "The entities asked for are more than an inline answer holds; the router is to "
            "ask for fewer at a time",
        )


# -- a request's federation field ------------------------------------------------------------------


@dataclass
class ServiceRead:
    """``{ _service { sdl } }``: answered with the subgraph's SDL."""

    alias: str
    selection: SelectionSetNode | None

    def answer(self, sdl: str) -> dict:
        service: dict[str, Any] = {}
        for sel in self.selection.selections if self.selection else ():
            if isinstance(sel, FieldNode):
                key = sel.alias.value if sel.alias else sel.name.value
                service[key] = sdl if sel.name.value == "sdl" else "_Service"
        return {"data": {self.alias: service}}


@dataclass
class _Group:
    alias: str
    type: EntityType
    hidden: Hidden = field(default_factory=Hidden)
    positions: list[int] = field(default_factory=list)
    keys: list[tuple[str, ...]] = field(default_factory=list)


@dataclass
class EntitiesRead:
    """``_entities``, rewritten into one governed read per entity type (``document``,
    ``variables``), and how each answer goes back to its representation."""

    alias: str
    document: DocumentNode | None  # None when the caller sees none of the entities' types
    variables: dict[str, Any]
    groups: list[_Group]
    count: int

    def answer(self, body: dict) -> dict:
        """The ``_entities`` answer from the governed read's ``body``: each representation's row
        with its ``__typename``, in the order given; null where the caller sees no row for it."""
        _refuse_redirected(body)
        data = body["data"]
        results: list[dict | None] = [None] * self.count
        for group in self.groups:
            by_key: dict[tuple[str, ...], dict] = {}
            for row in data[group.alias] or []:
                # The designated key is informational (REQ-393): the first row of a key answers it.
                by_key.setdefault(tuple(str(row[k]) for k in group.type.keys), row)
            for position, key in zip(group.positions, group.keys):
                row = by_key.get(key)
                if row is not None:
                    results[position] = {
                        "__typename": group.type.type_name,
                        **group.hidden.filled(row),
                    }
        return {"data": {self.alias: results}}


@dataclass
class FieldsRead:
    """Root fields a router asked for, some naming what the caller cannot see: ``document`` is
    what the caller can read of them, ``hidden`` what is answered null."""

    document: DocumentNode | None  # None when the caller can read none of it
    variables: dict[str, Any]
    hidden: Hidden

    def answer(self, body: dict) -> dict:
        _refuse_redirected(body)
        return {**body, "data": self.hidden.filled(body["data"])}


def routed_read(
    state: Any, surface: Any, role_id: str, query: str, variables: dict | None
) -> tuple[DocumentNode, EntitiesRead | FieldsRead] | None:
    """A request the caller's own schema refused, read by the schema the subgraph publishes: the
    document, and the governed read it comes to under the caller's ``surface``. None when it is no
    router's read, so the caller's own refusal stands: no subgraph is served, the published schema
    refuses it too, it is not one query, it asks for ``_service`` (its SDL names what the declared
    role sees, so only that role is given it), or what is left of it is not valid for the caller."""
    from provisa.api.role_surface import role_surface

    # Decided before the published schema is asked: what refuses a mutation speaks of the role
    # whose schema it is.
    operations = [d for d in parse(query).definitions if isinstance(d, OperationDefinitionNode)]
    if len(operations) != 1 or operations[0].operation != OperationType.QUERY:
        return None
    declared = subgraph(state)
    if not declared.enabled:
        return None
    assert declared.sdl_role is not None  # FederationConfig: enabled names its role
    published = role_surface(state, declared.sdl_role)
    if published is None:
        return None  # the declared role is no longer one of the org's: nothing is published
    org_id = state.active_org_id
    fed = federated(published, org_id, declared.sdl_role)
    try:
        document = parse_query(fed.schema, query, ctx=published.context)
    except UNSEEN:
        return None
    given = coerce_variable_defaults(document, variables)
    own = reader(surface, org_id, role_id)
    read = federation_read(document, given, fed, own)
    if isinstance(read, ServiceRead):
        return None
    if read is None:
        read = _fields_read(document, given, own)
    return None if read is None else (document, read)


def _fields_read(document: DocumentNode, variables: dict, own: Reader) -> FieldsRead | None:
    schema = own.surface.schema
    operation = next(d for d in document.definitions if isinstance(d, OperationDefinitionNode))
    kept, hidden = _Seen(own.surface, _fragments(document), variables).of(
        operation.selection_set.selections, schema.query_type
    )
    if any(node.name.value.startswith("__") for node in kept):
        return None  # introspection beside data: no router asks it
    if not kept:
        return FieldsRead(None, {}, hidden)
    body = SelectionSetNode(selections=tuple(kept))
    rewritten, values = _operation(operation, body, variables, [], {})
    if validate(schema, rewritten):
        return None
    return FieldsRead(rewritten, values, hidden)


def _fragments(document: DocumentNode) -> dict[str, FragmentDefinitionNode]:
    return {d.name.value: d for d in document.definitions if isinstance(d, FragmentDefinitionNode)}


def _operation(
    operation: OperationDefinitionNode,
    body: SelectionSetNode,
    variables: dict,
    definitions: list[VariableDefinitionNode],
    values: dict[str, Any],
) -> tuple[DocumentNode, dict[str, Any]]:
    """One query of ``body``, with ``definitions`` and ``values`` and those of ``operation``'s own
    variables that ``body`` still uses."""
    used = _variables_used([body]) - set(values)
    own = [d for d in operation.variable_definitions if d.variable.name.value in used]
    given = {n: variables[n] for n in (d.variable.name.value for d in own) if n in variables}
    return (
        DocumentNode(
            definitions=(
                OperationDefinitionNode(
                    operation=OperationType.QUERY,
                    name=None,
                    variable_definitions=tuple(own + definitions),
                    directives=(),
                    selection_set=body,
                ),
            )
        ),
        {**given, **values},
    )


def federation_read(
    document: DocumentNode, variables: dict | None, fed: Federated, own: Reader
) -> ServiceRead | EntitiesRead | None:
    """What a request asks of the subgraph: ``_service``, ``_entities``, or neither (None). A
    federation field is asked alone, as a router asks it. ``fed`` is what the subgraph publishes,
    ``own`` the caller, whose rights the read runs under."""
    operation = next(d for d in document.definitions if isinstance(d, OperationDefinitionNode))
    roots = operation.selection_set.selections
    names = [s.name.value for s in roots if isinstance(s, FieldNode)]
    if not {ENTITIES, SERVICE} & set(names):
        return None
    if len(roots) != 1:
        raise ApiError(
            400,
            "data.federation_field_alone",
            "_service and _entities are each asked alone, as a router asks them",
        )
    root = roots[0]
    assert isinstance(root, FieldNode)
    alias = root.alias.value if root.alias else root.name.value
    if root.name.value == SERVICE:
        return ServiceRead(alias, root.selection_set)
    return _entities_read(document, operation, root, alias, variables or {}, fed, own)


def _entities_read(
    document: DocumentNode,
    operation: OperationDefinitionNode,
    root: FieldNode,
    alias: str,
    variables: dict,
    fed: Federated,
    own: Reader,
) -> EntitiesRead:
    fragments = _fragments(document)
    (argument,) = [a for a in root.arguments if a.name.value == "representations"]
    from provisa.compiler.sql_where import _as_list

    representations = _as_list(value_from_ast_untyped(argument.value, variables))
    # What the router asks of each type: its inline fragments' (or named fragments') selections.
    asked: dict[str, list[SelectionNode]] = {}
    assert root.selection_set is not None
    for sel in root.selection_set.selections:
        if isinstance(sel, FragmentSpreadNode):
            fragment = fragments[sel.name.value]
            asked.setdefault(fragment.type_condition.name.value, []).extend(
                fragment.selection_set.selections
            )
        elif isinstance(sel, InlineFragmentNode) and sel.type_condition is not None:
            asked.setdefault(sel.type_condition.name.value, []).extend(sel.selection_set.selections)
        # A bare __typename: every entity answers its own.

    groups: dict[str, _Group] = {}
    for position, rep in enumerate(representations):
        type_name = rep.get("__typename") if isinstance(rep, dict) else None
        entity = fed.types.get(type_name) if isinstance(type_name, str) else None
        if entity is None:
            raise ApiError(
                400,
                "data.entity_type_unknown",
                f"Representation {position} names no entity of this subgraph: {type_name!r}",
                position=str(position),
            )
        missing = [k for k in entity.keys if k not in rep]
        if missing:
            raise ApiError(
                400,
                "data.entity_key_missing",
                f"Representation {position} of {type_name} has no {', '.join(missing)}",
                position=str(position),
            )
        entity = own.types.get(entity.type_name)
        if entity is None:
            continue  # the caller sees no such table, or not its key: no row to give it
        group = groups.setdefault(entity.type_name, _Group(f"e{len(groups)}", entity))
        group.positions.append(position)
        group.keys.append(tuple(str(rep[k]) for k in entity.keys))

    fields: list[FieldNode] = []
    values: dict[str, Any] = {}
    definitions: list[VariableDefinitionNode] = []
    schema = own.surface.schema
    seen = _Seen(own.surface, fragments, variables)
    for group in groups.values():
        entity = group.type
        root_field = schema.query_type.fields[entity.root_field]
        where_type = get_named_type(root_field.args["where"].type)
        assert isinstance(where_type, GraphQLInputObjectType)
        reps = [representations[p] for p in group.positions]
        where = _key_filter(group.alias, entity, reps, where_type, values, definitions)
        distinct = len(set(group.keys))
        kept, group.hidden = seen.of(
            asked.get(entity.type_name, []), schema.type_map[entity.type_name]
        )
        selections = [s for s in kept if s.name.value != "__typename"]
        selected = {s.name.value for s in selections if not s.alias}
        selections += [_field(k) for k in entity.keys if k not in selected]
        fields.append(
            FieldNode(
                alias=NameNode(value=group.alias),
                name=NameNode(value=entity.root_field),
                arguments=(
                    ArgumentNode(name=NameNode(value="where"), value=where),
                    ArgumentNode(
                        name=NameNode(value="limit"), value=IntValueNode(value=str(distinct))
                    ),
                ),
                directives=(),
                selection_set=SelectionSetNode(selections=tuple(selections)),
            )
        )

    if not fields:
        return EntitiesRead(alias, None, {}, [], len(representations))
    body = SelectionSetNode(selections=tuple(fields))
    rewritten, values = _operation(operation, body, variables, definitions, values)
    errors = validate(schema, rewritten)
    if errors:
        raise ApiError(
            400,
            "data.entities_invalid",
            "The entities asked for cannot be read as this role: "
            + "; ".join(e.message for e in errors),
        )
    return EntitiesRead(alias, rewritten, values, list(groups.values()), len(representations))


def _key_filter(
    alias: str,
    entity: EntityType,
    reps: list[dict],
    where_type: GraphQLInputObjectType,
    values: dict[str, Any],
    definitions: list[VariableDefinitionNode],
) -> ObjectValueNode:
    """The ``where`` that reads exactly the rows of ``reps``' keys, its values as variables
    typed as the role's filter types them: ``{k: {in: $..}}`` for a one-column key, an ``_or``
    of each representation's ``{k: {eq: $..}}`` columns for a composite one."""

    def variable(name: str, op: str, key: str, value: Any) -> VariableNode:
        comparison = get_named_type(where_type.fields[key].type)
        assert isinstance(comparison, GraphQLInputObjectType)
        gql_type = comparison.fields[op].type
        definitions.append(
            VariableDefinitionNode(
                variable=VariableNode(name=NameNode(value=name)),
                type=parse_type(str(gql_type)),
                directives=(),
            )
        )
        values[name] = value
        return VariableNode(name=NameNode(value=name))

    if len(entity.keys) == 1:
        (key,) = entity.keys
        in_values = list({json.dumps(r[key], sort_keys=True): r[key] for r in reps}.values())
        return _object({key: _object({"in": variable(f"{alias}_{key}", "in", key, in_values)})})
    each = []
    for i, rep in enumerate(reps):
        each.append(
            _object(
                {
                    k: _object({"eq": variable(f"{alias}_{i}_{k}", "eq", k, rep[k])})
                    for k in entity.keys
                }
            )
        )
    return _object({"_or": ListValueNode(values=tuple(each))})


def _object(fields: dict[str, Any]) -> ObjectValueNode:
    return ObjectValueNode(
        fields=tuple(ObjectFieldNode(name=NameNode(value=k), value=v) for k, v in fields.items())
    )


def _field(name: str) -> FieldNode:
    return FieldNode(
        alias=None, name=NameNode(value=name), arguments=(), directives=(), selection_set=None
    )


def _variables_used(nodes: list[Any]) -> set[str]:
    names: set[str] = set()

    class _Variables(Visitor):
        def enter_variable(self, variable: VariableNode, *_args: Any) -> None:
            names.add(variable.name.value)

    for node in nodes:
        visit(node, _Variables())
    return names


__all__ = [
    "EntitiesRead",
    "EntityType",
    "Federated",
    "FieldsRead",
    "Hidden",
    "Reader",
    "ServiceRead",
    "UNSEEN",
    "entity_types",
    "federated",
    "federation_read",
    "reader",
    "routed_read",
    "subgraph",
]
