# Copyright (c) 2026 Kenneth Stott
# Canary: fe7dee37-1a51-4599-a719-d5e9249736c4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL command-field builders (REQ-205–210, REQ-304, REQ-360–362).

Mutation-name derivation, JSON-Schema->GraphQL type conversion, and tracked
function/webhook command fields: a query command's field is a read field on Query,
a mutation command's an action field on Mutation (REQ-205). Extracted from
schema_gen.py; leaf module.
"""

from typing import cast

from graphql import (
    GraphQLArgument,
    GraphQLBoolean as _GraphQLBoolean,
    GraphQLField,
    GraphQLFloat as _GraphQLFloat,
    GraphQLInt as _GraphQLInt,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLScalarType,
    GraphQLString as _GraphQLString,
)

from provisa.compiler.naming import (
    apply_gql_name,
    domain_to_sql_name,
    mutation_style,
    to_pascal_case,
)
from provisa.compiler.type_map import JSONScalar
from provisa.security.mutation_authz import command_reachable
from provisa.compiler.schema_types import SchemaInput, _TableInfo, offers_domain  # noqa: F401  (annotations)

GraphQLString: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLString)
GraphQLInt: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLInt)
GraphQLBoolean: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLBoolean)
GraphQLFloat: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLFloat)

# A qualified "schema.table" return type has this many dot-separated parts.
_SCHEMA_TABLE_PARTS = 2

_ACTION_SCALAR_MAP: dict[str, GraphQLScalarType] = {
    "String": GraphQLString,
    "Int": GraphQLInt,
    "Float": GraphQLFloat,
    "Boolean": GraphQLBoolean,
    "DateTime": GraphQLString,
    "Date": GraphQLString,
    "BigInt": GraphQLString,
    "JSON": GraphQLString,
    # A command's arguments are stored with IR type names (core.models.FunctionArgument): each
    # one GraphQL has a scalar for is that scalar, so a default is a value of its declared type.
    "text": GraphQLString,
    "smallint": GraphQLInt,
    "integer": GraphQLInt,
    "float": GraphQLFloat,
    "double": GraphQLFloat,
    "boolean": GraphQLBoolean,
}
# REQ-1924: an argument typed with the IR type ``json`` takes any JSON value -- an object, a
# list, a scalar -- as the caller wrote it; a source operation's arguments are all of this type.
_IR_JSON = "json"


def _mutation_name(op: str, field_name: str, convention: str = "apollo_graphql") -> str:
    """Build mutation field name respecting the naming convention.

    apollo_graphql: 'insert' + 'orders' → 'insertOrders'
    snake/hasura_graphql: 'insert' + 'orders' → 'insert_orders'
    Domain-prefixed: 'insert' + 'sa__orders' → 'sa__insertOrders' or 'sa__insert_orders'
    """
    style = mutation_style(convention)
    if "__" in field_name:
        domain, table = field_name.split("__", 1)
        if style == "snake":
            return f"{domain}__{op}_{table}"
        return f"{domain}__{op}{table[0].upper()}{table[1:]}"
    if style == "snake":
        return f"{op}_{field_name}"
    return f"{op}{field_name[0].upper()}{field_name[1:]}"


def void_return_type() -> GraphQLNonNull:
    """A VOID command's field (REQ-2001): it answers an empty result, a list that is always
    empty -- GraphQL has no type of no fields."""
    return GraphQLNonNull(GraphQLList(GraphQLNonNull(cast(GraphQLScalarType, JSONScalar))))


def _json_schema_to_gql_type(schema: dict, type_name: str):
    """Convert a JSON Schema object/array definition to a GraphQL return type."""
    if not schema:
        return None
    top = schema.get("type", "object")
    if top == "array":
        props = (schema.get("items") or {}).get("properties") or {}
    else:
        props = schema.get("properties") or {}
    if not props:
        return None
    _JS_MAP = {
        "string": GraphQLString,
        "integer": GraphQLInt,
        "number": GraphQLFloat,
        "boolean": GraphQLBoolean,
    }
    gql_fields = {
        k: GraphQLField(
            _JS_MAP.get(
                (v.get("type") if isinstance(v, dict) else "string") or "string", GraphQLString
            )
        )
        for k, v in props.items()
    }
    obj = cast(GraphQLObjectType, GraphQLObjectType(type_name, lambda f=gql_fields: f))
    if top == "array":
        return GraphQLList(GraphQLNonNull(obj))
    return obj


class CommandFieldTaken(ValueError):
    """A command or webhook named for a GraphQL root field another command, or a table, already
    is: refused, naming both, rather than one replacing the other in the schema."""

    def __init__(self, root: str, field: str, command: str, holder: str) -> None:
        self.root = root
        self.field = field
        self.command = command
        self.holder = holder
        super().__init__(
            f"command {command!r} would be {root} field {field!r}, which {holder} already is"
        )


def _build_action_fields(  # REQ-205, REQ-206, REQ-207, REQ-208, REQ-209, REQ-210, REQ-304, REQ-305, REQ-360, REQ-361, REQ-362
    si: SchemaInput,
    obj_types: dict[int, GraphQLObjectType],
    tables: list["_TableInfo"],
    domain_alias_map: dict[str, str] | None = None,
) -> tuple[dict[str, GraphQLField], dict[str, GraphQLField]]:
    """Build query/mutation fields for tracked functions and webhooks.

    Returns (extra_query_fields, extra_mutation_fields).
    """
    # Build a lookup: (schema_name, table_name) → GraphQL object type
    table_type_lookup: dict[tuple[str, str], GraphQLObjectType] = {
        (t.schema_name, t.table_name): obj_types[t.table_id]
        for t in tables
        if t.table_id in obj_types
    }

    extra_query: dict[str, GraphQLField] = {}
    extra_mutation: dict[str, GraphQLField] = {}
    # field -> the command holding it, for each of the two root types: no two share one.
    held_by: dict[tuple[str, str], str] = {}

    def _gql_scalar(type_str: str):
        if type_str == _IR_JSON:
            return cast(GraphQLScalarType, JSONScalar)
        return _ACTION_SCALAR_MAP.get(type_str, GraphQLString)

    def _build_args(arguments: list[dict]) -> dict[str, GraphQLArgument]:
        """Each declared argument under its own name: a field's arguments and its return type's
        fields are separate namespaces, so nothing needs renaming."""
        return {
            a["name"]: GraphQLArgument(
                _gql_scalar(a.get("type", "String")),
                # REQ-2168: left out, the argument takes its default.
                **({"default_value": a["default"]} if "default" in a else {}),
            )
            for a in arguments
            if a.get("name")
        }

    def _build_callable_fields(
        items: list[dict],
        extra_query: dict[str, GraphQLField],
        extra_mutation: dict[str, GraphQLField],
        resolve_return_and_args,
    ) -> None:
        """Emit query/mutation fields for a list of callable items (functions or webhooks).

        Args:
            items: List of function or webhook dicts.
            extra_query: Accumulator for query fields (mutated in place).
            extra_mutation: Accumulator for mutation fields (mutated in place).
            resolve_return_and_args: Callable(item) → (gql_return, args) that computes
                the GraphQL return type and argument dict for one item.
        """
        from provisa.core.command_bindings import binding_name

        for item in items:
            # REQ-2168: the field is the command's GraphQL command binding; none when excluded.
            called = binding_name(item, "graphql")
            if called is None:
                continue
            domain_id = item.get("domain_id", "")
            # REQ-1531: a command sits in a domain, and a role is shown the commands of the
            # domains it reaches. One that names no domain — saving it is refused; a stored row
            # can still carry none — is in no domain any role reaches, so no role is shown it.
            # REQ-870: the one rule admission reads, so the schema offers what a call is admitted.
            if not domain_id or not command_reachable(item, si.role):
                continue
            # A per-domain schema offers only the commands of the domains it was asked for.
            if not offers_domain(si, domain_id):
                continue

            gql_return, args = resolve_return_and_args(item)

            if item.get("kind", "mutation") == "query":
                args["limit"] = GraphQLArgument(GraphQLInt)
                args["offset"] = GraphQLArgument(GraphQLInt)
                args["where"] = GraphQLArgument(cast(GraphQLScalarType, JSONScalar))
                args["order_by"] = GraphQLArgument(GraphQLList(GraphQLNonNull(GraphQLString)))

            gql_field = GraphQLField(
                gql_return,
                args=args,
                description=item.get("description"),
                # The command the field is, named where a field it collides with is refused.
                # REQ-1929: and its definition (domain, command bindings), from which every other
                # surface derives the operation it offers for this field (api/command_fields.py).
                extensions={"provisa_command": item["name"], "provisa_command_def": item},
            )
            # Apply the active GraphQL naming convention to the command name, exactly like table
            # fields (apollo_graphql -> camelCase). The reverse lookup in app_loaders applies the
            # SAME transform, so the emitted field name still routes back to the command (REQ-1156).
            field_key = apply_gql_name(called)
            if si.domain_prefix and domain_id:
                alias = (domain_alias_map or {}).get(domain_id) or domain_to_sql_name(domain_id)
                field_key = f"{alias}__{field_key}"

            root = "Query" if item.get("kind", "mutation") == "query" else "Mutation"
            holder = held_by.get((root, field_key))
            if holder is not None:
                # Two commands named for one field: one would replace the other in the schema.
                raise CommandFieldTaken(root, field_key, item["name"], f"command {holder!r}")
            held_by[(root, field_key)] = item["name"]
            if root == "Query":
                extra_query[field_key] = gql_field
            else:
                extra_mutation[field_key] = gql_field

    def _resolve_function(func: dict):
        from provisa.core.void_command import is_void

        if is_void(func):
            args = _build_args(func["arguments"] if isinstance(func["arguments"], list) else [])
            return void_return_type(), args
        returns_str = func.get("returns", "")
        # returns_str is "schema.table" — look up the GraphQL object type
        parts = returns_str.split(".", 1) if returns_str else []
        if len(parts) == _SCHEMA_TABLE_PARTS:
            ret_type = table_type_lookup.get((parts[0], parts[1]))
            gql_return = GraphQLList(GraphQLNonNull(ret_type)) if ret_type else GraphQLString
        else:
            return_schema = func.get("return_schema")
            if func.get("impl_kind") == "source_operation" or (
                func.get("impl_kind") in ("source_query", "builtin") and not return_schema
            ):
                # REQ-1924: the remote's answer, passed back as it gave it; REQ-1988: a native
                # query's documents, whose shape may differ from one to the next; REQ-1008: a
                # built-in's rows, whose columns the call decides (provisa.query_metric).
                gql_return = JSONScalar
            elif return_schema:
                type_name = to_pascal_case(func["name"]) + "ReturnType"
                gql_return = _json_schema_to_gql_type(return_schema, type_name) or GraphQLString
            else:
                gql_return = GraphQLString
        args = _build_args(func["arguments"] if isinstance(func["arguments"], list) else [])
        return gql_return, args

    def _resolve_webhook(wh: dict):
        returns_str = wh.get("returns") or ""
        inline = wh.get("inline_return_type") or []
        if returns_str:
            # normalize "source.schema.table" → look up by (schema, table)
            rparts = returns_str.split(".")
            if len(rparts) >= _SCHEMA_TABLE_PARTS:
                schema_part, table_part = rparts[-2], rparts[-1]
                ret_type = table_type_lookup.get((schema_part, table_part))
            else:
                ret_type = None
            gql_return = GraphQLList(GraphQLNonNull(ret_type)) if ret_type else GraphQLString
        elif inline:
            wh_type_name = to_pascal_case(wh["name"]) + "ReturnType"
            inline_fields = {
                f["name"]: GraphQLField(_gql_scalar(f.get("type", "String")))
                for f in inline
                if f.get("name")
            }
            wh_obj = cast(
                GraphQLObjectType, GraphQLObjectType(wh_type_name, lambda f=inline_fields: f)
            )
            gql_return = GraphQLList(GraphQLNonNull(wh_obj))
        else:
            gql_return = GraphQLString
        args = _build_args(wh["arguments"] if isinstance(wh["arguments"], list) else [])
        return gql_return, args

    _build_callable_fields(si.functions, extra_query, extra_mutation, _resolve_function)
    _build_callable_fields(si.webhooks, extra_query, extra_mutation, _resolve_webhook)

    return extra_query, extra_mutation
