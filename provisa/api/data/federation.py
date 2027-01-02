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
cannot see resolves to null; so does one whose key the caller reads masked, for no condition may
read the value under a mask. A caller may read a key masked on some rows and in clear on others:
one acting as several roles, or one reading a view, whose rows are masked where the tables it reads
are. The rows read in clear are the ones asked (``compiler.in_clear``, ``mv.view_in_clear``). One of
a view the caller's rights refuse, for what the view reads, is null as well, and the others are
answered (:func:`answerable`).
"""

# Requirements: REQ-259

from __future__ import annotations

import dataclasses
import math
import re
import uuid
import weakref
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal
from typing import Any

from graphql import (
    ArgumentNode,
    BooleanValueNode,
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLBoolean,
    GraphQLError,
    GraphQLIncludeDirective,
    GraphQLInputObjectType,
    GraphQLObjectType,
    GraphQLSchema,
    GraphQLSkipDirective,
    GraphQLUnionType,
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
    Undefined,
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

from provisa.api.data.graphql_http import GraphQLDocumentError
from provisa.api.errors import ApiError
from provisa.api.role_surface import RoleSurface, RoleSurfaceUnbuilt, role_surface
from provisa.compiler.federation import build_federation_schema, generate_federation_sdl
from provisa.compiler.in_clear import InClear, read_by
from provisa.compiler.parser import (
    GraphQLValidationError,
    coerce_variable_defaults,
    parse_query,
)
from provisa.core.ir_types import to_ir, type_name
from provisa.core.models import DERIVED_SOURCE_ID, FederationConfig
from provisa.security.masking import MaskingRule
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
    key, as the type's field names; ``by_row``, those of them the caller may read in clear on some
    rows and masked on others; ``kinds``, the kind of value each holds (:func:`_kind`)."""

    type_name: str
    root_field: str
    keys: tuple[str, ...]
    by_row: tuple[str, ...] = ()
    kinds: Mapping[str, str | None] = field(default_factory=dict)

    def key(self, row: Mapping[str, Any]) -> tuple[str | None, ...]:
        """The key of ``row``, one text for each spelling of a value: a uuid in capitals is the
        uuid, and ``1.50`` is ``1.5``. A null is no text, and so no row's key."""
        return tuple(_same_text(self.kinds.get(k), row[k]) for k in self.keys)


def entity_types(
    schema: GraphQLSchema,
    ctx: Any,
    in_clear: Callable[[int, str], bool | None] = lambda _table_id, _column: True,
) -> dict[str, EntityType]:
    """Each table of the role's surface with a designated primary key (REQ-393) whose key fields
    the role sees, by type name. A table whose key the role cannot see is not an entity of it, nor
    is one with a key column (table id, column) it reads ``in_clear`` on no row; None says it
    depends on the row."""
    found: dict[str, EntityType] = {}
    for field_name, meta in ctx.tables.items():
        if field_name != meta.field_name or meta.type_name in found:
            continue  # another root field of the same table (an alias of it)
        designated = ctx.pk_columns.get(meta.table_id)
        gql_type = schema.type_map.get(meta.type_name)
        if not designated or not isinstance(gql_type, GraphQLObjectType):
            continue
        clear = {col: in_clear(meta.table_id, col) for col in designated}
        if False in clear.values():
            continue
        keys = {col: ctx.physical_to_gql.get((meta.table_id, col)) for col in designated}
        if all(k is not None and k in gql_type.fields for k in keys.values()):
            types = dict(ctx.aggregate_columns[meta.table_id])
            found[meta.type_name] = EntityType(
                meta.type_name,
                field_name,
                tuple(keys.values()),
                by_row=tuple(k for col, k in keys.items() if clear[col] is None),
                kinds={k: _kind(types[col]) for col, k in keys.items()},
            )
    return found


@dataclass(frozen=True)
class Reader:
    """Whose rights a request runs under: the caller's own surface, role and masks."""

    surface: RoleSurface
    #: The surface's schema as the caller is served it (``api.person_schema``, REQ-2478).
    schema: GraphQLSchema
    role_id: str
    # (table id, role) -> {column: (rule, data type)}, as the governed read holds them.
    masks: Mapping[tuple[int, str], Mapping[str, tuple[MaskingRule, str]]]
    # The tables that are views, by id.
    views: frozenset[int] = frozenset()

    def types(self) -> dict[str, EntityType]:
        """The types the caller can be answered by key. One whose key the caller reads masked on
        every row is not among them: a condition on a masked column is refused (V005)."""
        return entity_types(self.schema, self.surface.context, self._in_clear)

    def _in_clear(self, table_id: int, column: str) -> bool | None:
        """Whether the caller reads ``column`` in clear, None where it depends on the row: by the
        table's own rules (``in_clear.read_by``). A view's is read under the rules of what the view
        reads as well, which are followed where its SQL is put into the statement
        (``mv.view_in_clear``): None, so that the statement asks it."""
        held = self.masks.get((table_id, self.role_id), {})
        own = read_by(self.surface.rls.member_reads.get(table_id), held.get(column), column)
        return None if own and table_id in self.views else own


def reader(state: Any, surface: RoleSurface, role_id: str, schema: GraphQLSchema) -> Reader:
    # What governs a surface is the model it was built for (RoleSurface.model).
    model = state if surface.model is None else surface.model
    views = _views(surface, model.view_sql_map)
    return Reader(surface, schema, role_id, model.masking_rules, views)


def _views(surface: RoleSurface, view_sql_map: Mapping[str, str]) -> frozenset[int]:
    """The ids of the tables of ``surface`` that are views."""
    if not view_sql_map:
        return frozenset()
    from provisa.compiler.view_expand import view_key

    return frozenset(
        meta.table_id
        for meta in surface.context.tables.values()
        if meta.source_id == DERIVED_SOURCE_ID
        or view_key(meta.schema_name, meta.original_table_name or meta.table_name) in view_sql_map
    )


@dataclass
class Federated:
    """The declared role's surface, as a subgraph: its schema with ``_service`` and
    ``_entities``, its SDL with ``@key`` on each entity type, and its entity types."""

    schema: GraphQLSchema
    sdl: str
    types: dict[str, EntityType]
    #: The role's schema as the caller is served it (REQ-2478), which this was made from.
    base: GraphQLSchema


# (org, role) -> the federated form of that role's surface. A surface is replaced whole at each
# build (role_surface.install_surface), so a kept form is reused only for the very surface, and the
# very schema of it the caller is served, it was made from. The surface is held weakly: once the
# runtime drops it, it and its form are freed.
_federated: dict[tuple[str | None, str], tuple[weakref.ref[RoleSurface], Federated]] = {}


def federated(
    surface: RoleSurface, org_id: str | None, role_id: str, base: GraphQLSchema
) -> Federated:
    """The federated form of ``surface``, of ``role_id`` in ``org_id``, made from ``base``: the
    role's schema as the caller is served it (``api.person_schema.served_schema``, REQ-2478)."""
    of = (org_id, role_id)
    kept = _federated.get(of)
    if kept is not None and kept[0]() is surface and kept[1].base is base:
        return kept[1]
    if base.query_type is None:
        raise ApiError(
            400,
            "data.subgraph_role_reads_nothing",
            f"The subgraph publishes the schema of role {role_id!r}, which has no query fields",
            role=role_id,
        )
    types = entity_types(base, surface.context)
    tables = [{"id": i, "_type_name": t.type_name} for i, t in enumerate(types.values())]
    keys = {i: list(t.keys) for i, t in enumerate(types.values())}
    made = Federated(
        build_federation_schema(base, tables, keys),
        generate_federation_sdl(base, {t.type_name: " ".join(t.keys) for t in types.values()}),
        types,
        base,
    )

    def freed(gone: weakref.ref[RoleSurface]) -> None:
        held = _federated.get(of)
        if held is not None and held[0] is gone:
            del _federated[of]

    _federated[of] = (weakref.ref(surface, freed), made)
    return made


# -- what the caller cannot see of a selection ------------------------------------------------------


@dataclass
class Hidden:
    """What was taken out of a selection because the caller's schema does not hold it, by response
    key: ``keys`` here, ``within`` below a field that stays; ``asked`` is every key of the
    selection, in the order asked. ``emptied``: nothing of the selection stayed, so it was read as
    a ``__typename`` nobody asked for."""

    asked: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    within: dict[str, Hidden] = field(default_factory=dict)
    emptied: bool = False

    def __bool__(self) -> bool:
        return bool(self.keys or self.within or self.emptied)

    def filled(self, value: Any) -> Any:
        """``value``, the governed answer of the selection, with a null for each part taken out,
        in the order asked; what the read added of its own (an entity's key) follows."""
        if isinstance(value, list):
            return [self.filled(v) for v in value]
        if value is None:
            return None
        out: dict[str, Any] = {}
        for k in self.asked:
            if k in self.keys:
                out[k] = None
            elif k in value:
                out[k] = self.within[k].filled(value[k]) if k in self.within else value[k]
        for k, v in value.items():
            if k not in out and not (self.emptied and k == "__typename"):
                out[k] = v
        return out


def _key(node: FieldNode) -> str:
    return node.alias.value if node.alias else node.name.value


class _Seen:
    """Takes out of a router's selections what the caller's schema does not hold. The selections
    returned are plain fields: fragments are expanded and @skip/@include decided, for the
    compiler reads fields alone."""

    def __init__(
        self,
        surface: RoleSurface,
        published: GraphQLSchema,
        fragments: dict[str, FragmentDefinitionNode],
        variables: dict,
    ) -> None:
        self._row_types = {meta.type_name for meta in surface.context.tables.values()}
        self._published = published
        self._fragments = fragments
        self._variables = variables

    def _included(self, node: SelectionNode) -> bool:
        try:
            skip = get_directive_values(GraphQLSkipDirective, node, self._variables)
            include = get_directive_values(GraphQLIncludeDirective, node, self._variables)
        except GraphQLError as exc:
            # A variable the document requires and the request does not give.
            raise GraphQLDocumentError([exc.message]) from exc
        return not (skip and skip["if"]) and (include is None or include["if"])

    def _applies(self, condition: str, published: GraphQLObjectType) -> bool:
        """Whether a fragment on ``condition`` is asked of a ``published`` object."""
        if condition == published.name:
            return True
        named = self._published.type_map[condition]
        return isinstance(named, GraphQLUnionType) and self._published.is_sub_type(named, published)

    def asked(self, selections: Any, published: GraphQLObjectType) -> dict[str, list[FieldNode]]:
        """The fields ``selections`` ask of an object of the ``published`` type, by response key,
        in the order asked."""
        found: dict[str, list[FieldNode]] = {}
        self._fields(selections, published, found, set())
        return found

    def _fields(
        self,
        selections: Any,
        published: GraphQLObjectType,
        found: dict[str, list[FieldNode]],
        read: set[str],
    ) -> None:
        """``read``: the named fragments this selection set has read, each read once however often
        it is spread, as GraphQL collects a selection set's fields."""
        for sel in selections:
            if not self._included(sel):
                continue
            if isinstance(sel, FieldNode):
                found.setdefault(_key(sel), []).append(sel)
                continue
            if isinstance(sel, FragmentSpreadNode):
                if sel.name.value in read:
                    continue
                read.add(sel.name.value)
            fragment = (
                self._fragments[sel.name.value] if isinstance(sel, FragmentSpreadNode) else sel
            )
            assert isinstance(fragment, (FragmentDefinitionNode, InlineFragmentNode))
            condition = fragment.type_condition
            if condition is None or self._applies(condition.name.value, published):
                self._fields(fragment.selection_set.selections, published, found, read)

    def of(
        self, selections: Any, published: GraphQLObjectType, own_type: GraphQLObjectType
    ) -> tuple[list[FieldNode], Hidden]:
        """The fields ``selections`` ask of a ``published`` object that the caller's ``own_type``
        holds, and what it does not."""
        asked = self.asked(selections, published)
        kept: list[FieldNode] = []
        hidden = Hidden(asked=list(asked))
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
            published_below = get_named_type(published.fields[node.name.value].type)
            assert isinstance(published_below, GraphQLObjectType)  # its one union is _entities'
            if not isinstance(below, GraphQLObjectType):
                hidden.keys.append(key)  # a value to the caller, an object to the published schema
                continue
            inner, unseen = self.of(
                [s for n in nodes if n.selection_set for s in n.selection_set.selections],
                published_below,
                below,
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
    typenames: list[str] = field(default_factory=list)  # the response keys __typename is asked by
    positions: list[int] = field(default_factory=list)
    keys: list[tuple[str | None, ...]] = field(default_factory=list)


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
            by_key: dict[tuple[str | None, ...], dict] = {}
            for row in data[group.alias] or []:
                # The designated key is informational (REQ-393): the first row of a key answers it.
                by_key.setdefault(group.type.key(row), row)
            for position, key in zip(group.positions, group.keys):
                row = by_key.get(key)
                if row is not None:
                    named = dict.fromkeys(group.typenames, group.type.type_name)
                    results[position] = {
                        "__typename": group.type.type_name,
                        **group.hidden.filled({**row, **named}),
                    }
        return {"data": {self.alias: results}}

    def fields(self) -> dict[str, FieldNode]:
        """Each group's own read, by the group's alias."""
        if self.document is None:
            return {}
        return {_key(field): field for field in _plain_fields(self._operation().selection_set)}

    def reading(self, fields: Mapping[str, FieldNode]) -> EntitiesRead:
        """This read with each group read as ``fields`` has it; one it does not have is answered
        null."""
        groups = [g for g in self.groups if g.alias in fields]
        if not fields:
            return dataclasses.replace(self, document=None, variables={}, groups=groups)
        body = SelectionSetNode(selections=tuple(fields.values()))
        document, variables = _operation(self._operation(), body, self.variables, [], {})
        return dataclasses.replace(self, document=document, variables=variables, groups=groups)

    def _operation(self) -> OperationDefinitionNode:
        assert self.document is not None  # asked of a read that reads
        (operation,) = self.document.definitions
        assert isinstance(operation, OperationDefinitionNode)  # _operation writes one query
        return operation


def _plain_fields(selections: SelectionSetNode | None) -> list[FieldNode]:
    """The fields of a selection :class:`_Seen` made, which are plain fields alone."""
    return [f for f in selections.selections if isinstance(f, FieldNode)] if selections else []


#: Whether the caller's rights refuse the one root field given.
_Refused = Callable[[FieldNode], Awaitable[bool]]


async def without_refused(
    field: FieldNode,
    hidden: Hidden,
    of: GraphQLObjectType,
    row_types: Collection[str],
    refused: _Refused,
) -> FieldNode | None:
    """``field``, which reads rows ``of`` a type and is ``refused``, with each part of it the
    caller's rights refuse taken out and told to ``hidden``; None where its rows themselves are
    refused. ``row_types``: the types whose rows are the caller's to know of."""
    inner = _plain_fields(field.selection_set)
    values = [f for f in inner if f.selection_set is None]
    if len(values) == len(inner):
        return None
    rows = values
    if not rows:
        if of.name not in row_types:
            return None
        rows = [_field("__typename")]
    if await refused(_selecting(field, rows)):
        return None
    kept: list[FieldNode] = []
    for part in inner:
        key = _key(part)
        if part.selection_set is None:
            kept.append(part)
            continue

        async def below(nested: FieldNode) -> bool:
            return await refused(_selecting(field, [*rows, nested]))

        if not await below(part):
            kept.append(part)
            continue
        asked = [_key(f) for f in _plain_fields(part.selection_set)]
        unseen = hidden.within.get(key) or Hidden(asked=asked)
        part_of = get_named_type(of.fields[part.name.value].type)
        assert isinstance(part_of, GraphQLObjectType)  # it has a selection
        read = await without_refused(part, unseen, part_of, row_types, below)
        if read is None:
            hidden.keys.append(key)
            continue
        hidden.within[key] = unseen
        kept.append(read)
    if not kept:
        kept, hidden.emptied = rows, True
    answered = _selecting(field, kept)
    # Each part was judged beside the rows alone: what is refused together is not answered.
    return None if await refused(answered) else answered


def _selecting(field: FieldNode, selections: list[FieldNode]) -> FieldNode:
    return FieldNode(
        alias=field.alias,
        name=field.name,
        arguments=field.arguments,
        directives=field.directives,
        selection_set=SelectionSetNode(selections=tuple(selections)),
    )


async def answerable(read: EntitiesRead, state: Any, surface: RoleSurface, role_id: str):
    """``read`` without what the caller's rights refuse, each group judged by the pipeline's own
    governance of the statement it comes to. A view the caller is served may read what the caller
    is not, which refuses every read of it: REQ-259 answers its entities null, as those of a type
    the caller cannot see; a field nested in an entity that is refused so is null by itself
    (:func:`without_refused`), and the rest of the batch is answered as asked. Judged before anything is read, and
    only where a statement reads a view: a table the caller's own schema holds is not refused.

    What refuses a statement for its size, or an operator's floor, refuses the request."""
    from provisa.compiler.complexity import ComplexityLimitExceeded
    from provisa.compiler.sql_gen import SampleRefused, compile_query
    from provisa.core.operator_floor import OperatorFloorError
    from provisa.core.request_context import current_session_vars
    from provisa.mv.view_read import view_names, views_read
    from provisa.pgwire._pipeline import _govern_compiled
    from provisa.pgwire.governed_plan import ModelView, role_governance

    view_map = state.view_sql_map
    if read.document is None or not view_map:
        return read
    names = view_names(view_map, role_governance(state, surface, role_id).table_map)

    async def refused_of(asked: EntitiesRead) -> set[str]:
        assert asked.document is not None  # it reads a field at least
        try:
            fields = compile_query(asked.document, surface.context, asked.variables)
        except SampleRefused as exc:
            raise GraphQLDocumentError([str(exc)]) from exc
        refused: set[str] = set()
        for compiled in fields:
            statement = compiled.pipeline_statement()
            if not views_read(statement.tree, view_map, names):
                continue
            view = ModelView(state, role_id, statement.text, surface)
            try:
                await _govern_compiled(statement, view, current_session_vars.get(), sdl_joins=True)
            except (ComplexityLimitExceeded, OperatorFloorError):
                raise
            except PermissionError:
                refused.add(compiled.root_field)
        return refused

    async def refused_alone(field: FieldNode) -> bool:
        return bool(await refused_of(read.reading({_key(field): field})))

    refused = await refused_of(read)
    if not refused:
        return read
    row_types = {meta.type_name for meta in surface.context.tables.values()}
    fields: dict[str, FieldNode] = {}
    asked = read.fields()
    for group in read.groups:
        kept: FieldNode | None = asked[group.alias]
        if group.alias in refused:
            of = surface.schema.type_map[group.type.type_name]
            assert isinstance(of, GraphQLObjectType)
            kept = await without_refused(kept, group.hidden, of, row_types, refused_alone)
        if kept is not None:
            fields[group.alias] = kept
    return read.reading(fields)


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
    state: Any,
    surface: Any,
    role_id: str,
    schema: GraphQLSchema,
    query: str,
    variables: dict | None,
) -> tuple[DocumentNode, EntitiesRead | FieldsRead] | None:
    """A request the caller's own ``schema`` refused, read by the schema the subgraph publishes: the
    document, and the governed read it comes to under the caller's ``surface``. None when it is no
    router's read, so the caller's own refusal stands: no subgraph is served, the published schema
    refuses it too, it is not one query, it asks for ``_service`` (its SDL names what the declared
    role sees, so only that role is given it), or what is left of it is not valid for the caller."""
    # Decided before the published schema is asked: what refuses a mutation speaks of the role
    # whose schema it is.
    operations = [d for d in parse(query).definitions if isinstance(d, OperationDefinitionNode)]
    if len(operations) != 1 or operations[0].operation != OperationType.QUERY:
        return None
    declared = subgraph(state)
    if not declared.enabled:
        return None
    assert declared.sdl_role is not None  # FederationConfig: enabled names its role
    try:
        published = role_surface(state, declared.sdl_role)
    except RoleSurfaceUnbuilt:
        # REQ-259: the declared role only publishes a schema, and with none built nothing is
        # published. Its failed build is logged where it failed (role_surface.LazySurface) and is
        # not this caller's error, who is answered as with no subgraph.
        return None
    if published is None:
        return None  # the declared role is no longer one of the org's: nothing is published
    if published.schema.query_type is None:
        return None  # it reads nothing: nothing is published, and that is not this caller's error
    org_id = state.active_org_id
    fed = federated(published, org_id, declared.sdl_role, published.schema)
    try:
        document = parse_query(fed.schema, query, ctx=published.context)
    except UNSEEN:
        return None
    given = coerce_variable_defaults(document, variables)
    own = reader(state, surface, role_id, schema)
    read = federation_read(document, given, fed, own)
    if isinstance(read, ServiceRead):
        return None
    if read is None:
        read = _fields_read(document, given, fed, own)
    return None if read is None else (document, read)


def _fields_read(
    document: DocumentNode, variables: dict, fed: Federated, own: Reader
) -> FieldsRead | None:
    schema = own.schema
    operation = next(d for d in document.definitions if isinstance(d, OperationDefinitionNode))
    seen = _Seen(own.surface, fed.schema, _fragments(document), variables)
    if schema.query_type is None:
        return None  # the caller reads nothing, and is told so by its own schema
    published = fed.schema.query_type
    assert published is not None  # build_federation_schema: a subgraph has its query fields
    selections = operation.selection_set.selections
    asked = seen.asked(selections, published)
    if any(node.name.value.startswith("__") for nodes in asked.values() for node in nodes):
        return None  # introspection beside data: no router asks it
    kept, hidden = seen.of(selections, published, schema.query_type)
    if not kept:
        return FieldsRead(None, {}, hidden)
    body = SelectionSetNode(selections=tuple(kept))
    rewritten, values = _operation(operation, body, variables, [], {})
    if validate(schema, rewritten):
        return None
    return FieldsRead(rewritten, values, hidden)


def _fragments(document: DocumentNode) -> dict[str, FragmentDefinitionNode]:
    return {d.name.value: d for d in document.definitions if isinstance(d, FragmentDefinitionNode)}


def _root_names(
    selections: Any, fragments: dict[str, FragmentDefinitionNode], walked: set[str]
) -> Iterator[str]:
    """The name of each root field of ``selections``, inside a fragment or not. ``walked``: the
    named fragments read already."""
    for sel in selections:
        if isinstance(sel, FieldNode):
            yield sel.name.value
        elif isinstance(sel, InlineFragmentNode):
            yield from _root_names(sel.selection_set.selections, fragments, walked)
        elif sel.name.value not in walked:
            walked.add(sel.name.value)
            fragment = fragments[sel.name.value]
            yield from _root_names(fragment.selection_set.selections, fragments, walked)


def _operation(
    operation: OperationDefinitionNode,
    body: SelectionSetNode,
    variables: dict,
    definitions: list[VariableDefinitionNode],
    values: dict[str, Any],
) -> tuple[DocumentNode, dict[str, Any]]:
    """One query of ``body``, with ``definitions`` and ``values`` and those of ``operation``'s own
    variables that ``body`` still uses."""
    used = _variables_used([body])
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
    if {ENTITIES, SERVICE}.isdisjoint(_root_names(roots, _fragments(document), set())):
        return None
    root = roots[0]
    if len(roots) != 1 or not isinstance(root, FieldNode):
        raise ApiError(
            400,
            "data.federation_field_alone",
            "_service and _entities are each asked alone and in no fragment, as a router asks them",
        )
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
    (argument,) = [a for a in root.arguments if a.name.value == "representations"]
    from provisa.compiler.sql_where import _as_list

    given = value_from_ast_untyped(argument.value, variables)
    if given is None or given is Undefined:  # null, or a variable the request does not give
        raise GraphQLDocumentError(
            ["Argument 'representations' of required type '[_Any!]!' was given no value."]
        )
    representations = _as_list(given)
    assert root.selection_set is not None

    own_types = own.types()
    groups: dict[str, _Group] = {}
    compared: dict[str, dict[str, GraphQLInputObjectType]] = {}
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
        entity = own_types.get(entity.type_name)
        if entity is None:
            # The caller sees no such table, or not its key: no row to give it, and nothing to say
            # of the key, whatever the representation holds.
            continue
        missing = [k for k in entity.keys if k not in rep]
        if missing:
            raise ApiError(
                400,
                "data.entity_key_missing",
                f"Representation {position} of {type_name} has no {', '.join(missing)}",
                position=str(position),
            )
        if entity.type_name not in compared:
            compared[entity.type_name] = _key_comparisons(own, entity)
        _require_key_values(position, entity, rep, compared[entity.type_name])
        group = groups.setdefault(entity.type_name, _Group(f"e{len(groups)}", entity))
        group.positions.append(position)
        group.keys.append(entity.key(rep))

    fields: list[FieldNode] = []
    wheres: list[tuple[EntityType, ObjectValueNode]] = []
    values: dict[str, Any] = {}
    definitions: list[VariableDefinitionNode] = []
    schema = own.schema
    seen = _Seen(own.surface, fed.schema, _fragments(document), variables)
    taken = {d.variable.name.value for d in operation.variable_definitions}
    for group in groups.values():
        entity = group.type
        # Each key once, however often and however spelled it is asked.
        reps = list(
            {key: representations[p] for p, key in zip(group.positions, group.keys)}.values()
        )
        comparisons = compared[entity.type_name]
        where = _key_filter(group.alias, entity, reps, comparisons, values, definitions, taken)
        wheres.append((entity, where))
        distinct = len(set(group.keys))
        published = fed.schema.type_map[entity.type_name]
        own_type = schema.type_map[entity.type_name]
        assert isinstance(published, GraphQLObjectType) and isinstance(own_type, GraphQLObjectType)
        # What the router asks of the type: the fragments on it, and those on the union it is of.
        kept, group.hidden = seen.of(root.selection_set.selections, published, own_type)
        group.typenames = [_key(s) for s in kept if s.name.value == "__typename"]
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
    for entity, where in wheres:
        # Provisa's own condition, which no schema declares: written once the read is validated.
        where.fields = (
            *where.fields,
            *(
                ObjectFieldNode(name=NameNode(value=InClear(k)), value=BooleanValueNode(value=True))
                for k in entity.by_row
            ),
        )
    return EntitiesRead(alias, rewritten, values, list(groups.values()), len(representations))


def _key_comparisons(own: Reader, entity: EntityType) -> dict[str, GraphQLInputObjectType]:
    """How the caller's schema compares each key field of ``entity``."""
    query = own.schema.query_type
    assert query is not None  # it holds the entity's root field (Reader.types)
    where_type = get_named_type(query.fields[entity.root_field].args["where"].type)
    assert isinstance(where_type, GraphQLInputObjectType)
    compared = {k: get_named_type(where_type.fields[k].type) for k in entity.keys}
    return {k: t for k, t in compared.items() if isinstance(t, GraphQLInputObjectType)}


def _require_key_values(
    position: int,
    entity: EntityType,
    rep: dict,
    comparisons: dict[str, GraphQLInputObjectType],
) -> None:
    """Refuse, naming it, a key value its column cannot be compared with (:func:`_is_value`). A
    null is no row's key, and no error."""
    for key in entity.keys:
        value = rep[key]
        if value is None:
            continue
        boolean = get_named_type(comparisons[key].fields["eq"].type) is GraphQLBoolean
        kind = "boolean" if boolean else entity.kinds.get(key)
        if not _is_value(kind, value):
            raise ApiError(
                400,
                "data.entity_key_invalid",
                f"Representation {position} of {entity.type_name}: {value!r} is no value of "
                f"{key} ({kind})",
                position=str(position),
            )


#: The kinds of value a key is checked as (``ir_types``). A key of any other type is compared as
#: it is given.
_WHOLE = frozenset({"smallint", "integer", "bigint"})
_FLOATS = frozenset({"float", "double"})
_NUMBERS = _WHOLE | _FLOATS | {"numeric"}
_DAYS = frozenset({"date", "timestamp", "timestamptz"})
_TEXTS = frozenset({"text", "varchar", "character varying", "char", "character", "bpchar"})
#: A day of any year, with a clock and an offset where they are given; and PostgreSQL's two ends
#: of time.
_DAY = re.compile(
    r"(\d{4,5})-(\d\d)-(\d\d)(?:[T ](\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?)"
    r"(?:Z|[+-](?:0\d|1[0-5])(?::?[0-5]\d)?)?)?( BC)?|-?infinity"
)
#: The first whole year, BC, of PostgreSQL's calendar.
_FIRST_YEAR_BC = 4713
#: A whole number, and any number, written as text.
_WHOLE_TEXT = re.compile(r"[+-]?[0-9]{1,1000}")
_NUMBER_TEXT = re.compile(r"[+-]?[0-9]{1,1000}(?:\.[0-9]{0,1000})?(?:[eE][+-]?[0-9]{1,3})?")


def _kind(data_type: str) -> str | None:
    """The kind of value a column of the registered ``data_type`` holds, None for one a key is not
    checked as."""
    kind = to_ir(data_type)
    if kind == "text":
        # What names no type of the vocabulary is held as text too, and is none.
        return kind if type_name(data_type) in _TEXTS else None
    return kind if kind in _NUMBERS | _DAYS | {"boolean", "uuid"} else None


def _is_value(kind: str | None, value: Any) -> bool:
    """Whether ``value``, as JSON gives it, can be compared with a column of ``kind``."""
    if kind is None:
        return True
    if kind == "boolean":
        return isinstance(value, bool)
    if kind in _NUMBERS and isinstance(value, (int, float)):
        return not isinstance(value, bool) and math.isfinite(value)
    if not isinstance(value, str) or not _is_text(value):
        return False
    if kind in _DAYS:
        return _is_day(value)
    if kind == "uuid":
        try:
            uuid.UUID(value)
        except ValueError:
            return False
    elif kind in _NUMBERS:
        written = _WHOLE_TEXT if kind in _WHOLE else _NUMBER_TEXT
        if written.fullmatch(value) is None:
            return False
        return kind not in _FLOATS or math.isfinite(float(value))
    return True


def _is_text(value: str) -> bool:
    """Whether a source can hold ``value`` as text: no NUL, and no half of a character."""
    return "\x00" not in value and not any("\ud800" <= c <= "\udfff" for c in value)


def _is_day(value: str) -> bool:
    found = _DAY.fullmatch(value)
    if found is None:
        return False
    year, month, day, clock, before = found.groups()
    if year is None:
        return True
    if int(year) == 0 or (before and int(year) > _FIRST_YEAR_BC):
        return False  # 1 BC is the year before 1
    try:
        # The calendar repeats every 400 years, and holds more of them than Python's.
        date(2000 + int(year) % 400, int(month), int(day))
        time.fromisoformat(clock or "00:00")
    except ValueError:
        return False
    return True


def _same_text(kind: str | None, value: Any) -> str | None:
    """``value`` of a column of ``kind`` as one text, however it is spelled; None for a null."""
    if value is None:
        return None
    if kind == "uuid":
        return str(uuid.UUID(str(value)))
    if kind in _NUMBERS:
        # Every digit is kept: ``normalize`` would round a long number to another one's key.
        sign, digits, exponent = Decimal(str(value)).as_tuple()
        figures = "".join(map(str, digits)).lstrip("0")
        whole = figures.rstrip("0")
        if not isinstance(exponent, int):  # a row's NaN, which is no key asked
            return str(value)
        if not whole:
            return "0"
        return f"{'-' * sign}{whole}e{exponent + len(figures) - len(whole)}"
    return str(value)


def _key_filter(
    alias: str,
    entity: EntityType,
    reps: list[dict],
    comparisons: dict[str, GraphQLInputObjectType],
    values: dict[str, Any],
    definitions: list[VariableDefinitionNode],
    taken: set[str],
) -> ObjectValueNode:
    """The ``where`` that reads exactly the rows of ``reps``' keys, its values as variables
    typed as the role's filter types them. A column whose filter takes a list is compared with
    all the values it has beside the same values of the other columns: ``{k: {in: $..}}`` for a
    one-column key, for a composite one an ``_or`` of ``{a: {eq: $..}, b: {in: $..}}``, the listed
    column the one of most values. One whose filter takes no list (a boolean's) is an ``_or`` of
    ``{k: {eq: $..}}``. No variable is named as one of the request's own (``taken``) is."""

    def variable(name: str, op: str, key: str, value: Any) -> VariableNode:
        while name in taken:
            name = f"_{name}"
        gql_type = comparisons[key].fields[op].type
        definitions.append(
            VariableDefinitionNode(
                variable=VariableNode(name=NameNode(value=name)),
                type=parse_type(str(gql_type)),
                directives=(),
            )
        )
        values[name] = value
        return VariableNode(name=NameNode(value=name))

    def spelled(key: str, value: Any) -> Any:
        kind = entity.kinds.get(key)
        if kind == "uuid" and value is not None:
            # A source reads fewer spellings of a uuid than are one uuid's.
            return _same_text(kind, value)
        if isinstance(value, str) and kind in _WHOLE | _FLOATS:
            # A number past its column's range is no row's key; as text a source refuses it.
            return int(value) if kind in _WHOLE else float(value)
        return value

    def values_of(key: str) -> int:
        return len({_same_text(entity.kinds.get(key), rep[key]) for rep in reps})

    lists = [k for k in entity.keys if "in" in comparisons[k].fields]
    listed = max(lists, key=values_of, default=None)
    rest = [k for k in entity.keys if k != listed]
    beside: dict[tuple[str | None, ...], list[dict]] = {}
    for rep in reps:
        beside.setdefault(tuple(_same_text(entity.kinds.get(k), rep[k]) for k in rest), []).append(
            rep
        )
    each = []
    for i, alike in enumerate(beside.values()):
        named = f"{alias}_{i}" if rest else alias
        columns = {}
        for k in entity.keys:
            if k == listed:
                values_in = [spelled(k, rep[k]) for rep in alike]
                columns[k] = _object({"in": variable(f"{named}_{k}", "in", k, values_in)})
            else:
                given = spelled(k, alike[0][k])
                columns[k] = _object({"eq": variable(f"{named}_{k}", "eq", k, given)})
        each.append(_object(columns))
    return each[0] if not rest else _object({"_or": ListValueNode(values=tuple(each))})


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
    "answerable",
    "entity_types",
    "federated",
    "federation_read",
    "reader",
    "routed_read",
    "subgraph",
]
