# Copyright (c) 2026 Kenneth Stott
# Canary: 6c64b26a-d137-42d5-8328-43f5e9f69ce8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationships left out for a GraphQL statement's reader (REQ-2426, amended 2026-12-20, EVERY
RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE, and THE ORDER, AND A FAILURE NAMES ONLY WHAT THE QUERY
WROTE).

The order: only approved relationships are in the model; those whose target (or junction) the
reader cannot read are removed for that reader (``CompilationContext.left_out_fields``); the
statement is compiled over what remains. A selection of a removed relationship is taken out of the
statement with everything under it, so the rest runs and answers as if it were never asked. Where
taking it out leaves the statement unable to compile (a selection with nothing left to select, a
condition on the relationship), the refusal names only what the statement wrote.

Each removal is recorded (:class:`LeftOut`), server-side only, on the root it was found under.
"""

# Requirements: REQ-2426

from __future__ import annotations

from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass, field

from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    GraphQLError,
    InlineFragmentNode,
    ListValueNode,
    ObjectValueNode,
    OperationDefinitionNode,
    SelectionNode,
    SelectionSetNode,
    ValueNode,
)

from provisa.compiler.sql_types import CompilationContext, LeftOut


class NotAvailable(GraphQLError):
    """A statement that cannot compile once a relationship is left out for its reader, told by
    the names the statement wrote alone (REQ-2426, THE ORDER, AND A FAILURE NAMES ONLY WHAT THE
    QUERY WROTE)."""


@dataclass
class _Found:
    left_out: list[LeftOut] = field(default_factory=list)


def _said(node: FieldNode) -> str:
    return node.alias.value if node.alias else node.name.value


def _selections(
    selection_set: SelectionSetNode,
    type_name: str,
    ctx: CompilationContext,
    found: _Found,
    owner: str,
) -> SelectionSetNode:
    """``selection_set`` under ``type_name`` without the selections of relationships left out
    for the reader, each recorded in ``found``. ``owner``: the field holding it, as written."""
    kept: list[SelectionNode] = []
    changed = False
    first = len(found.left_out)
    for sel in selection_set.selections:
        new: SelectionNode = sel
        if isinstance(sel, FieldNode):
            removed = ctx.left_out_fields.get((type_name, sel.name.value))
            if removed is not None:
                found.left_out.append(LeftOut(removed[0], _said(sel), removed[1]))
                changed = True
                continue
            if sel.selection_set is not None:
                join = ctx.joins.get((type_name, sel.name.value))
                # A relationship's rows are its target's; any other field holding a selection
                # (an aggregate's nodes, a connection's edges) reads the same table's.
                below = join.target.type_name if join is not None else type_name
                inner = _selections(sel.selection_set, below, ctx, found, _said(sel))
                if inner is not sel.selection_set:
                    new = copy(sel)
                    new.selection_set = inner
        elif isinstance(sel, InlineFragmentNode):
            inner = _selections(sel.selection_set, type_name, ctx, found, owner)
            if inner is not sel.selection_set:
                new = copy(sel)
                new.selection_set = inner
        changed = changed or new is not sel
        kept.append(new)
    if not changed:
        return selection_set
    if not kept:
        said = ", ".join(lo.said for lo in found.left_out[first:])
        raise NotAvailable(f"{said} is not available to you, so {owner} has nothing to select")
    out = copy(selection_set)
    out.selections = tuple(kept)
    return out


def leave_out_root(
    sel: FieldNode, type_name: str, ctx: CompilationContext
) -> tuple[FieldNode, tuple[LeftOut, ...]]:
    """Root field ``sel`` of table type ``type_name`` without the relationships left out for the
    reader, and what was left out under it."""
    if not ctx.left_out_fields or sel.selection_set is None:
        return sel, ()
    found = _Found()
    inner = _selections(sel.selection_set, type_name, ctx, found, _said(sel))
    if inner is sel.selection_set:
        return sel, ()
    new = copy(sel)
    new.selection_set = inner
    return new, tuple(found.left_out)


def for_validation(
    document: DocumentNode,
    ctx: CompilationContext,
    root_type: Mapping[str, str],
) -> DocumentNode:
    """``document`` as the role's schema validates it: each root field (its table's type by
    ``root_type``, root field name -> type name) and each fragment without the relationships left
    out for the reader. A root field ``root_type`` does not name is kept for validation to
    answer."""
    if not ctx.left_out_fields:
        return document
    definitions = []
    changed = False
    for definition in document.definitions:
        new = definition
        if isinstance(definition, OperationDefinitionNode):
            roots: list[SelectionNode] = []
            for sel in definition.selection_set.selections:
                if isinstance(sel, FieldNode) and sel.name.value in root_type:
                    sel, _ = leave_out_root(sel, root_type[sel.name.value], ctx)
                roots.append(sel)
            if any(a is not b for a, b in zip(roots, definition.selection_set.selections)):
                selection_set = copy(definition.selection_set)
                selection_set.selections = tuple(roots)
                new = copy(definition)
                new.selection_set = selection_set
        elif isinstance(definition, FragmentDefinitionNode):
            inner = _selections(
                definition.selection_set,
                definition.type_condition.name.value,
                ctx,
                _Found(),
                definition.name.value,
            )
            if inner is not definition.selection_set:
                new = copy(definition)
                new.selection_set = inner
        changed = changed or new is not definition
        definitions.append(new)
    if not changed:
        return document
    out = copy(document)
    out.definitions = tuple(definitions)
    return out


def refuse_condition_on_left_out(document: DocumentNode, ctx: CompilationContext) -> None:
    """A statement the schema rejects that conditions on a relationship left out for its reader
    (a ``where`` or ``order_by`` naming it) is refused by the relationship's name as written."""
    names = {name for _type, name in ctx.left_out_fields}
    if not names:
        return

    def values(value: ValueNode) -> None:
        if isinstance(value, ObjectValueNode):
            for f in value.fields:
                if f.name.value in names:
                    raise NotAvailable(
                        f"{f.name.value} is not available to you, so the condition on it "
                        "cannot be computed"
                    )
                values(f.value)
        elif isinstance(value, ListValueNode):
            for v in value.values:
                values(v)

    def selections(selection_set: SelectionSetNode | None) -> None:
        if selection_set is None:
            return
        for sel in selection_set.selections:
            if isinstance(sel, FieldNode):
                for arg in sel.arguments or ():
                    values(arg.value)
                selections(sel.selection_set)
            elif isinstance(sel, InlineFragmentNode):
                selections(sel.selection_set)

    for definition in document.definitions:
        if isinstance(definition, (OperationDefinitionNode, FragmentDefinitionNode)):
            selections(definition.selection_set)
