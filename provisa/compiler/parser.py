# Copyright (c) 2026 Kenneth Stott
# Canary: 7af1e236-832c-4e9b-b7e1-1542c0d6e9e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Parse and validate GraphQL operations against a generated schema.

Uses graphql-core directly (REQ-007). No third-party GraphQL framework.
"""

# Requirements: REQ-007, REQ-011, REQ-039, REQ-300

from typing import TYPE_CHECKING

from graphql import (
    DocumentNode,
    GraphQLError,
    GraphQLSchema,
    OperationType,
    parse,
    validate,
)
from graphql.language.ast import (
    BooleanValueNode,
    EnumValueNode,
    FloatValueNode,
    IntValueNode,
    ListValueNode,
    NullValueNode,
    ObjectValueNode,
    OperationDefinitionNode,
    StringValueNode,
)


if TYPE_CHECKING:
    from provisa.compiler.sql_gen import CompilationContext


class GraphQLValidationError(Exception):
    """Raised when a GraphQL query fails validation against the schema."""

    def __init__(self, errors: list):
        self.errors = errors
        messages = "; ".join(str(e) for e in errors)
        super().__init__(f"GraphQL validation failed: {messages}")


def _refuse_unoffered_writes(
    document: DocumentNode, schema: GraphQLSchema, ctx: "CompilationContext"
) -> None:  # REQ-209, REQ-1925
    """A mutation field naming a table the role reads, for an operation the table does not take,
    is refused by name (``data.write_not_supported``) — the refusal every surface gives such a
    write. The schema offers a table only the mutations its source takes and the role holds a
    write grant for (REQ-2074), so the field is absent and validation alone would answer with an
    unnamed "Cannot query field". Where the source takes the operation, what the role lacks is the
    grant, and it is refused as every surface refuses a write with no grant."""
    from graphql import OperationDefinitionNode, OperationType

    from provisa.compiler.mutation_gen import _get_mutation_meta
    from provisa.compiler.write_admission import WriteNotSupported, no_grant

    mutation_type = schema.mutation_type
    offered = set(mutation_type.fields) if mutation_type is not None else set()
    for definition in document.definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        if definition.operation != OperationType.MUTATION:
            continue
        for selection in definition.selection_set.selections:
            name = getattr(getattr(selection, "name", None), "value", None)
            if name is None or name in offered:
                continue
            try:
                operation, _field, table = _get_mutation_meta(name, ctx)
            except ValueError:
                continue  # names no table the role reads: validation answers it
            if operation == "upsert":
                # An upsert inserts or updates: what is missing is the insert, unless the table's
                # insert field is offered, in which case it is the update.
                operation = "update" if name.replace("upsert", "insert", 1) in offered else "insert"
            if operation in ctx.write_ops.get(table.table_id, frozenset()):
                raise no_grant(ctx.role_id, table.table_name, operation)
            raise WriteNotSupported(
                table.table_name, operation, ctx.write_limits.get(table.table_id)
            )


def parse_query(  # REQ-007, REQ-011, REQ-039
    schema: GraphQLSchema,
    query: str,
    variables: dict | None = None,
    *,
    ctx: "CompilationContext",
) -> DocumentNode:
    """Parse and validate a GraphQL query string against a schema.

    Args:
        schema: The graphql-core schema to validate against.
        query: GraphQL query string.
        variables: Optional variable values (validated at execution, not here).

    Returns:
        Validated DocumentNode ready for compilation.

    Raises:
        GraphQLValidationError: If the query is invalid against the schema.
        WriteNotSupported: If a mutation names a table the role reads for an operation the
            table does not take (``ctx`` resolves the field to its table).
        graphql.error.GraphQLSyntaxError: If the query has syntax errors.
    """
    from provisa.compiler.left_out import (
        NotAvailable,
        for_validation,
        refuse_condition_on_left_out,
    )

    document = parse(query)
    # REQ-2426: the relationships left out for the reader are taken out before validation, so a
    # statement naming one validates as if it were never asked; the document returned keeps them,
    # and compile_query leaves them out again, recording each on its root (compiler.left_out).
    try:
        errors = validate(schema, for_validation(document, ctx, _root_types(document, ctx)))
    except NotAvailable as exc:
        raise GraphQLValidationError([exc]) from exc
    except GraphQLError as exc:
        if not any(
            isinstance(d, OperationDefinitionNode) and d.operation == OperationType.SUBSCRIPTION
            for d in document.definitions
        ):
            raise
        # graphql-core collects a subscription's root fields with no variable's value, and raises
        # at a condition that reads one. The specification allows no condition there (5.2.4.1).
        message = "A subscription's root field takes no @skip or @include that reads a variable"
        raise GraphQLValidationError([GraphQLError(message, exc.nodes)]) from exc
    if errors:
        _refuse_missing_capability(document, ctx)
        _refuse_unoffered_writes(document, schema, ctx)
        try:
            refuse_condition_on_left_out(document, ctx)
        except NotAvailable as exc:
            raise GraphQLValidationError([exc]) from exc
        raise GraphQLValidationError(errors)
    return document


def _root_types(document: DocumentNode, ctx: "CompilationContext") -> dict[str, str]:
    """Each query root field of ``document`` that names a table of ``ctx`` -> the table's type
    (REQ-2426: the type its relationships are registered under)."""
    from provisa.compiler import names_table

    if not ctx.left_out_fields:
        return {}
    out: dict[str, str] = {}
    for definition in document.definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        for sel in definition.selection_set.selections:
            name = getattr(getattr(sel, "name", None), "value", None)
            if name is None or name in out:
                continue
            resolved = names_table.root_field(ctx, name)
            if resolved is not None:
                out[name] = resolved[1].type_name
    return out


#: How a root field names its table beyond the table's own field name (query and mutation forms).
_FIELD_SUFFIXES = ("_aggregate", "_by_pk", "_connection", "_stream")
_FIELD_PREFIXES = ("insert_", "update_", "delete_", "upsert_")


def _refuse_missing_capability(document: DocumentNode, ctx: "CompilationContext") -> None:
    """A field naming a system domain's table, or ``_meta``, the role holds no capability for is
    refused naming the capability (REQ-1132); the schema offers it no such field, so validation
    alone would answer an unnamed "Cannot query field"."""
    from graphql import FieldNode, OperationDefinitionNode, visit
    from graphql.language import Visitor

    from provisa.security.rights import ListedOnly, MissingDomainCapability

    if not ctx.missing_capability and not ctx.listed_only:
        return

    class _Names(Visitor):
        def enter_field(self, node: FieldNode, *_args: object) -> None:
            for candidate in table_field_candidates(node.name.value):
                domain = ctx.missing_capability.get(candidate)
                if domain is not None:
                    raise MissingDomainCapability(ctx.role_id or "", domain)
                listed = ctx.listed_only.get(candidate)
                if listed is not None:
                    raise ListedOnly(ctx.role_id or "", listed)

    for definition in document.definitions:
        if isinstance(definition, OperationDefinitionNode):
            visit(definition, _Names())


def table_field_candidates(name: str) -> list[str]:
    """The table field names a root field ``name`` could stand for."""
    out = [name]
    for prefix in _FIELD_PREFIXES:
        if name.startswith(prefix):
            out.append(name[len(prefix) :])
    for base in list(out):
        for suffix in _FIELD_SUFFIXES:
            if base.endswith(suffix):
                out.append(base[: -len(suffix)])
    return out


def _ast_default_to_python(
    node: object,  # object-ok: graphql-core AST value nodes share no common base type; return is a heterogeneous Python scalar
) -> object:  # object-ok: heterogeneous Python scalar (str, int, float, bool, None, list, dict)
    """Convert an AST default value node to a Python value."""
    if isinstance(node, StringValueNode):
        return node.value
    if isinstance(node, IntValueNode):
        return int(node.value)
    if isinstance(node, FloatValueNode):
        return float(node.value)
    if isinstance(node, BooleanValueNode):
        return node.value
    if isinstance(node, EnumValueNode):
        return node.value
    if isinstance(node, NullValueNode):
        return None
    if isinstance(node, ListValueNode):
        return [_ast_default_to_python(v) for v in node.values]
    if isinstance(node, ObjectValueNode):
        return {f.name.value: _ast_default_to_python(f.value) for f in node.fields}
    return None


def coerce_variable_defaults(  # REQ-300
    document: DocumentNode,
    variables: dict | None,
) -> dict:
    """Return a variables dict with defaults applied for any missing variables.

    GraphQL spec §6.4.1: if a variable is missing from the supplied variables
    but has a default value in the operation definition, the default is used.
    """
    result: dict = dict(variables) if variables else {}
    for defn in document.definitions:
        if not isinstance(defn, OperationDefinitionNode):
            continue
        for var_def in defn.variable_definitions:
            name = var_def.variable.name.value
            if name not in result and var_def.default_value is not None:
                result[name] = _ast_default_to_python(var_def.default_value)
    return result
