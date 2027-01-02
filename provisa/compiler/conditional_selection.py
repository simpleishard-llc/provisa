# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1f0c5e-83d7-4a29-9e46-d0c7a25f31b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL's ``@skip`` and ``@include``, applied to a parsed document before it is planned (REQ-007).

Both stand on a field, a fragment spread or an inline fragment (GraphQL specification, 3.13.1 and
3.13.2): a selection is kept unless a ``@skip(if: true)`` or an ``@include(if: false)`` stands on
it. Every reader of the document after this step sees the same selection, with neither directive
in it. Validation comes before it and reads the whole document, as the specification has it.

A field whose every selection is left out keeps its braces, empty: it answers ``{}`` for each of
its objects, and an operation left with no field answers ``{"data": {}}``. The grammar writes no
empty selection, so an empty one is always this step's."""

# Requirements: REQ-007, REQ-011

from __future__ import annotations

from collections.abc import Mapping
from copy import copy
from typing import Any

from graphql import (
    DirectiveNode,
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLDirective,
    GraphQLError,
    GraphQLIncludeDirective,
    GraphQLSkipDirective,
    InlineFragmentNode,
    OperationDefinitionNode,
    SelectionNode,
    SelectionSetNode,
    print_ast,
)
from graphql.execution.values import get_directive_values

#: Each directive, and the value of its ``if`` that leaves the selection out.
_LEAVES_OUT: dict[str, tuple[GraphQLDirective, bool]] = {
    GraphQLSkipDirective.name: (GraphQLSkipDirective, True),
    GraphQLIncludeDirective.name: (GraphQLIncludeDirective, False),
}


def selected(document: DocumentNode, variables: Mapping[str, Any]) -> DocumentNode:
    """``document`` with what its ``@skip`` and ``@include`` leave out taken out, by the request's
    ``variables`` (their defaults among them, ``parser.coerce_variable_defaults``). ``document`` is
    not changed: it may be kept for its text and read by another request with other variables. It
    is returned itself when it has neither directive.

    Raises GraphQLError for an ``if`` whose variable has no value, or one that is no Boolean."""
    values = dict(variables)
    emptied: set[str] = set()
    definitions: list[Any] = list(document.definitions)
    for at, definition in enumerate(definitions):
        if isinstance(definition, (OperationDefinitionNode, FragmentDefinitionNode)):
            definitions[at] = _with(definition, _kept(definition.selection_set, values, emptied))
    # A fragment left with nothing selects nothing where it is spread, which may leave another so.
    while True:
        gone = {
            d.name.value
            for d in definitions
            if isinstance(d, FragmentDefinitionNode) and not d.selection_set.selections
        }
        if gone <= emptied:
            break
        emptied |= gone
        for at, definition in enumerate(definitions):
            if isinstance(definition, (OperationDefinitionNode, FragmentDefinitionNode)):
                definitions[at] = _with(
                    definition, _kept(definition.selection_set, values, emptied)
                )
    if all(new is old for new, old in zip(definitions, document.definitions)):
        return document
    out = copy(document)
    out.definitions = tuple(
        d
        for d in definitions
        if not (isinstance(d, FragmentDefinitionNode) and d.name.value in emptied)
    )
    return out


def selects_nothing(document: DocumentNode) -> bool:
    """Whether every field of ``document``'s operations was left out. A document with no operation
    is not one: it never asked for anything."""
    operations = [d for d in document.definitions if isinstance(d, OperationDefinitionNode)]
    return bool(operations) and not any(d.selection_set.selections for d in operations)


def is_emptied(node: FieldNode) -> bool:
    """Whether ``node`` is a field of objects whose every selection was left out."""
    return node.selection_set is not None and not node.selection_set.selections


def holds_emptied(node: FieldNode) -> bool:
    """Whether ``node``, or a field at any depth inside it, is one :func:`is_emptied` names."""
    if node.selection_set is None:
        return False
    return is_emptied(node) or any(
        holds_emptied(sel) for sel in node.selection_set.selections if isinstance(sel, FieldNode)
    )


def _with(node: Any, selection_set: SelectionSetNode) -> Any:
    """``node`` holding ``selection_set``: itself when it does."""
    if selection_set is node.selection_set:
        return node
    out = copy(node)
    out.selection_set = selection_set
    return out


def _kept(
    selection_set: SelectionSetNode, variables: dict[str, Any], emptied: set[str]
) -> SelectionSetNode:
    """``selection_set`` without what is left out of it, at every depth, nor the spreads of the
    fragments ``emptied`` names."""
    kept: list[SelectionNode] = []
    for sel in selection_set.selections:
        if _is_left_out(sel, variables):
            continue
        new = _unconditional(sel)
        if isinstance(new, FragmentSpreadNode) and new.name.value in emptied:
            continue
        if isinstance(new, (FieldNode, InlineFragmentNode)) and new.selection_set is not None:
            new = _with(new, _kept(new.selection_set, variables, emptied))
            if isinstance(new, InlineFragmentNode) and not new.selection_set.selections:
                continue
        kept.append(new)
    if len(kept) == len(selection_set.selections) and all(
        new is old for new, old in zip(kept, selection_set.selections)
    ):
        return selection_set
    out = copy(selection_set)
    out.selections = tuple(kept)
    return out


def _conditions(node: SelectionNode) -> list[DirectiveNode]:
    return [d for d in node.directives or () if d.name.value in _LEAVES_OUT]


def _unconditional(node: SelectionNode) -> SelectionNode:
    """``node`` without its ``@skip`` and ``@include``."""
    if not _conditions(node):
        return node
    out = copy(node)
    out.directives = tuple(d for d in node.directives if d.name.value not in _LEAVES_OUT)
    return out


def _is_left_out(node: SelectionNode, variables: dict[str, Any]) -> bool:
    left_out = False
    for condition in _conditions(node):  # each is read, so each that cannot be is refused
        directive, leaves_out = _LEAVES_OUT[condition.name.value]
        given = get_directive_values(directive, node, variables)
        assert given is not None  # the directive stands on the node
        value = given["if"]
        # graphql-core takes a variable's value as one already coerced to its type: these are as
        # the client sent them, and the text "false" is no Boolean.
        if not isinstance(value, bool):
            raise GraphQLError(
                f"{print_ast(condition)}: Boolean cannot represent a non boolean value: {value!r}",
                condition,
            )
        left_out = left_out or value is leaves_out
    return left_out
