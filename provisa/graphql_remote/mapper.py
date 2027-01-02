# Copyright (c) 2026 Kenneth Stott
# Canary: 8120ef97-e240-4db8-8f69-20a2ddbb4ac6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Map GraphQL introspection to Provisa tables + functions (REQ-308, REQ-312)."""

# Requirements: REQ-307, REQ-308, REQ-309, REQ-310, REQ-311, REQ-312, REQ-313
from __future__ import annotations

from provisa.compiler.naming import apply_sql_name
from provisa.core.repositories.relationship import REMOTE_OFFERED_PREFIX

_SCALAR_TO_PROVISA = {
    "String": "text",
    "ID": "text",
    "Int": "integer",
    "Float": "numeric",
    "Boolean": "boolean",
}


def _unwrap_type(type_ref: dict) -> tuple[str, str]:
    """Unwrap NON_NULL/LIST wrappers; return (kind, name) of the leaf type."""
    while type_ref.get("kind") in ("NON_NULL", "LIST"):
        next_ref = type_ref.get("ofType")
        if not next_ref:
            break
        type_ref = next_ref
    return type_ref.get("kind", "SCALAR"), type_ref.get("name", "")


def _gql_to_provisa_type(type_ref: dict) -> str:
    kind, name = _unwrap_type(type_ref)
    if kind == "SCALAR":
        return _SCALAR_TO_PROVISA.get(name, "text")
    # Non-scalar (OBJECT, ENUM, etc.) → JSON string in V1
    return "jsonb"


def _gql_to_column_type(type_ref: dict) -> str:
    """The type of a column or answer field: a list (``[String!]!``) is answered as a list per
    row, so it is json, as an OpenAPI array or an OData collection is -- never its leaf scalar's
    type, which the Arrow read refuses a list for. An argument keeps its leaf scalar's type
    (:func:`_gql_to_provisa_type`): GraphQL coerces one value to a list."""
    if _is_list_type(type_ref):
        return "jsonb"
    return _gql_to_provisa_type(type_ref)


def _build_gql_field_selection(
    fields: list[dict],
    types: list[dict],
    depth: int = 0,
    max_depth: int = 5,
    max_list_depth: int = 2,
    max_list_items: int = 100,
    path: frozenset[str] = frozenset(),
) -> str:
    """Recursively build a GQL selection string for object type fields.

    ``path`` holds the types already entered on the way down: a field whose type is one of them
    is left out, so a schema whose types refer back to each other is walked once per type along
    any one path instead of once per depth level."""
    if depth > max_depth:
        return "__typename"
    parts = []
    for f in fields or []:
        if _build_required_args(f):
            continue  # cannot be selected without an argument nothing here supplies
        is_list = _is_list_type(f["type"])
        if is_list and depth >= max_list_depth:
            continue
        kind, name = _unwrap_type(f["type"])
        if kind in ("SCALAR", "ENUM"):
            parts.append(f["name"])
        elif kind in _COMPOSITE_KINDS and name:
            sub_type = _find_type(types, name)
            if _is_connection(sub_type):
                continue  # a connection is a table of its own (_map_connection_table)
            if name in path:
                continue
            if sub_type and sub_type.get("fields"):
                sub_sel = _build_gql_field_selection(
                    sub_type["fields"],
                    types,
                    depth + 1,
                    max_depth,
                    max_list_depth,
                    max_list_items,
                    path | {name},
                )
                field_ref = f["name"] + (_list_limit_arg(f, max_list_items) if is_list else "")
                parts.append(f"{field_ref} {{ {sub_sel} }}")
    return " ".join(parts) if parts else "__typename"


# Kinds selected with a sub-selection. An INTERFACE is selected by the fields it declares.
_COMPOSITE_KINDS = ("OBJECT", "INTERFACE")


def _has_field(type_def: dict | None, name: str) -> bool:
    return any(f["name"] == name for f in (type_def or {}).get("fields") or [])


def _list_limit_arg(field: dict, max_list_items: int) -> str:
    """The row-limit argument a list field takes, as ``(arg: N)``: ``first`` (Relay,
    PostGraphile, pg_graphql) or ``limit`` (Hasura). Empty when the field declares neither -- a
    field given an argument it does not declare is rejected by the remote. A field whose
    introspection carries no ``args`` at all keeps ``first``."""
    if "args" not in field:
        return f"(first: {max_list_items})"
    arg_names = {a["name"] for a in field.get("args") or []}
    for arg in ("first", "limit"):
        if arg in arg_names:
            return f"({arg}: {max_list_items})"
    return ""


def _is_connection(type_def: dict | None) -> bool:
    """Whether a type is a Relay connection: page information beside a row list."""
    return _has_field(type_def, "pageInfo") and (
        _has_field(type_def, "nodes") or _has_field(type_def, "edges")
    )


def _connection_rows(type_def: dict | None, types: list[dict]) -> tuple[list[str], str] | None:
    """For a Relay connection type, the path from the connection to its rows and the row type's
    name -- ``(["nodes"], "Issue")``, or ``(["edges", "node"], "Issue")`` where the connection has
    no ``nodes`` shorthand. None when the type is not a connection, or its rows are not a type with
    fields of its own (a union)."""
    if not type_def or not _is_connection(type_def):
        return None
    by_name = {f["name"]: f for f in type_def.get("fields") or []}
    if "nodes" in by_name:
        kind, name = _unwrap_type(by_name["nodes"]["type"])
        return (["nodes"], name) if kind in _COMPOSITE_KINDS and name else None
    _, edge_name = _unwrap_type(by_name["edges"]["type"])
    edge_type = _find_type(types, edge_name)
    node = next((f for f in (edge_type or {}).get("fields") or [] if f["name"] == "node"), None)
    if node is None:
        return None
    kind, name = _unwrap_type(node["type"])
    return (["edges", "node"], name) if kind in _COMPOSITE_KINDS and name else None


def _is_list_type(type_ref: dict) -> bool:
    """Return True if the outermost non-NON_NULL wrapper is LIST."""
    while type_ref.get("kind") == "NON_NULL":
        type_ref = type_ref.get("ofType", {})
    return type_ref.get("kind") == "LIST"


def _build_object_fields_recursive(
    fields: list[dict],
    types: list[dict],
    depth: int = 0,
    max_depth: int = 5,
    max_list_depth: int = 2,
    max_list_items: int = 100,
    path: frozenset[str] = frozenset(),
) -> list[dict]:
    """Build structured object field dicts (with nested 'fields') from GQL type fields. ``path``
    is as in :func:`_build_gql_field_selection`; the two walk the same fields."""
    if depth > max_depth:
        return []
    result = []
    for f in fields or []:
        if _build_required_args(f):
            continue
        if _is_list_type(f["type"]) and depth >= max_list_depth:
            continue
        kind, name = _unwrap_type(f["type"])
        if kind in ("SCALAR", "ENUM"):
            result.append({"name": f["name"], "type": _gql_to_column_type(f["type"])})
        elif kind in _COMPOSITE_KINDS and name:
            obj_type = _find_type(types, name)
            if _is_connection(obj_type):
                continue
            if name in path:
                continue
            if obj_type and obj_type.get("fields"):
                sub_fields = _build_object_fields_recursive(
                    obj_type["fields"],
                    types,
                    depth + 1,
                    max_depth,
                    max_list_depth,
                    max_list_items,
                    path | {name},
                )
                if sub_fields:
                    result.append(
                        {
                            "name": f["name"],
                            "type": "jsonb" if _is_list_type(f["type"]) else "object",
                            "fields": sub_fields,
                        }
                    )
    return result


def _build_columns(
    fields: list[dict],
    types: list[dict] | None = None,
    max_object_depth: int = 5,
    max_list_depth: int = 2,
    max_list_items: int = 100,
) -> list[dict]:
    from provisa.compiler.naming import apply_sql_name as _apply_sql_name

    result = []
    for f in fields or []:
        if _build_required_args(f):
            continue  # a column is selected bare; one that needs an argument cannot be
        kind, name = _unwrap_type(f["type"])
        col: dict = {
            "name": f["name"],
            "type": _gql_to_column_type(f["type"]),
            "description": f.get("description") or None,
        }
        if kind == "UNION" and types is not None:
            col["gql_selection"] = f"{f['name']} {{ __typename }}"
        elif kind in _COMPOSITE_KINDS and types is not None and name:
            obj_type = _find_type(types, name)
            if _is_connection(obj_type):
                # A connection is a table of its own (_map_connection_table), never a column: a
                # row would otherwise carry, for every connection its type has, a read the
                # remote must compute per row.
                continue
            if obj_type and obj_type.get("fields"):
                sub_sel = _build_gql_field_selection(
                    obj_type["fields"],
                    types,
                    0,
                    max_object_depth,
                    max_list_depth,
                    max_list_items,
                    frozenset({name}),
                )
                col["gql_selection"] = f"{f['name']} {{ {sub_sel} }}"
                col["gql_object_fields"] = _build_object_fields_recursive(
                    obj_type["fields"],
                    types,
                    0,
                    max_object_depth,
                    max_list_depth,
                    max_list_items,
                    frozenset({name}),
                )
                col["gql_object_type"] = name
                col["gql_is_list"] = _is_list_type(f["type"])
        if col.get("gql_selection"):
            # The store lands the column under its sql name. Alias the selection to it, so the
            # response is keyed as the store expects whichever process reads the table.
            sql_name = _apply_sql_name(f["name"])
            if sql_name != f["name"]:
                col["gql_selection"] = f"{sql_name}: {col['gql_selection']}"
        result.append(col)
    return result


def _gql_type_string(type_ref: dict) -> str:
    """Reconstruct GQL type string for variable declarations (e.g. 'Int!', '[String!]!')."""
    kind = type_ref.get("kind")
    if kind == "NON_NULL":
        return _gql_type_string(type_ref.get("ofType", {})) + "!"
    if kind == "LIST":
        return f"[{_gql_type_string(type_ref.get('ofType', {}))}]"
    return type_ref.get("name", "String")


_LIMIT_ARGS = {"first", "limit"}
_OFFSET_ARGS = {"offset"}
_CURSOR_ARGS = {"after"}


def detect_pagination_args(args: list[dict]) -> dict:
    """Return pagination arg names by sniffing field args for common server patterns.

    Priority for limit: "first" (PostGraphile/Relay/pg_graphql) > "limit" (Hasura).
    Returns {"limit_arg": str|None, "offset_arg": str|None, "cursor_arg": str|None,
    "cursor_type": str|None}; ``cursor_type`` is the ``after`` argument's type as the schema
    states it (``String``, PostGraphile's ``Cursor``), which a query declares its cursor
    variable with.
    """
    arg_names = {a["name"] for a in (args or [])}
    if "first" in arg_names:
        limit_arg = "first"
    elif "limit" in arg_names:
        limit_arg = "limit"
    else:
        limit_arg = None
    offset_arg = "offset" if "offset" in arg_names else None
    cursor_arg = "after" if "after" in arg_names else None
    cursor_type = next((_gql_type_string(a["type"]) for a in args if a["name"] == "after"), None)
    return {
        "limit_arg": limit_arg,
        "offset_arg": offset_arg,
        "cursor_arg": cursor_arg,
        "cursor_type": cursor_type,
    }


def cursor_type_in_schema(schema: dict, field_name: str, rows_path: list[str]) -> str:
    """The type of the ``after`` argument of the connection a table reads, as ``schema`` (an
    introspected schema) states it: for a table whose stored spec predates ``cursor_type``.
    The connection field is the root field ``field_name`` itself, or the field ``rows_path``
    names on the object it returns. Raises when the schema has no such field or it takes no
    ``after``."""
    types = schema["types"]
    by_edges = rows_path[-2:] == ["edges", "node"]
    holders = rows_path[: -2 if by_edges else -1]
    root = _find_type(types, schema["queryType"]["name"]) or {}
    current = next((f for f in root.get("fields") or [] if f["name"] == field_name), None)
    for holder in holders:
        if current is None:
            break
        _, type_name = _unwrap_type(current["type"])
        owner = _find_type(types, type_name) or {}
        current = next((f for f in owner.get("fields") or [] if f["name"] == holder), None)
    after = next((a for a in (current or {}).get("args") or [] if a["name"] == "after"), None)
    if after is None:
        raise ValueError(
            f"{field_name}: the source's stored schema has no connection field "
            f"{'.'.join([field_name, *holders])} taking `after`, so the table's cursor type is unknown"
        )
    return _gql_type_string(after["type"])


def _build_required_args(field: dict) -> list[dict]:
    """Return required arg metadata for non-null args with no default value."""
    result = []
    for arg in field.get("args") or []:
        if arg.get("type", {}).get("kind") == "NON_NULL" and arg.get("defaultValue") is None:
            result.append(
                {
                    "name": arg["name"],
                    "gql_type": _gql_type_string(arg["type"]),
                    "provisa_type": _gql_to_provisa_type(arg["type"]),
                }
            )
    return result


def _build_optional_args(field: dict) -> list[dict]:  # REQ-1986
    """The arguments a caller may leave out (nullable, or with a default), as parameters of the
    table: a steward may make one required. The page arguments Provisa itself sends
    (:func:`detect_pagination_args`) are not the caller's."""
    args = field.get("args") or []
    paging = {
        name for key, name in detect_pagination_args(args).items() if name and key != "cursor_type"
    }
    required = {a["name"] for a in _build_required_args(field)}
    return [
        {
            "name": arg["name"],
            "gql_type": _gql_type_string(arg["type"]),
            "provisa_type": _gql_to_provisa_type(arg["type"]),
        }
        for arg in args
        if arg["name"] not in required and arg["name"] not in paging
    ]


def _build_return_schema(fields: list[dict]) -> list[dict]:
    """Build inline_return_type compatible schema from object fields."""
    return [{"name": f["name"], "type": _gql_to_column_type(f["type"])} for f in (fields or [])]


# The types list last searched and its index by name. A schema's mapping looks types up
# many thousands of times over the same list; one list is held at a time.
_type_index: tuple[list[dict], dict[str | None, dict]] | None = None


def _find_type(types: list[dict], name: str) -> dict | None:
    global _type_index  # noqa: PLW0603 -- a one-entry cache, replaced whole
    if _type_index is None or _type_index[0] is not types:
        by_name: dict[str | None, dict] = {}
        for t in types:
            by_name.setdefault(t.get("name"), t)  # the first of a name, as a scan would find
        _type_index = (types, by_name)
    return _type_index[1].get(name)


def _infer_fk_columns(
    field_name: str,
    gql_type_name: str,
    source_scalar_names: set[str],
    types: list[dict],
) -> tuple[str, str]:
    """Infer (source_column, target_column) from naming conventions.

    For a many-to-one object field named F of type T:
    - Check source scalars for {F}{TargetField.capitalize()} pattern for each
      scalar field on T. The first match wins.
    - Returns ("", "") when no match is found.
    """
    target_type = _find_type(types, gql_type_name)
    if not target_type:
        return "", ""
    scalar_fields = [
        f["name"]
        for f in (target_type.get("fields") or [])
        if _unwrap_type(f["type"])[0] in ("SCALAR", "ENUM")
    ]
    for sf in scalar_fields:
        candidate = field_name + sf[0].upper() + sf[1:]
        if candidate in source_scalar_names:
            return candidate, sf
    return "", ""


def _detect_relationships(  # REQ-313
    tables: list[dict],
    types: list[dict],
    queryable_type_names: set[str],
    type_to_table: dict[str, str],
    only: set[str] | None = None,
) -> list[dict]:
    """Emit relationships for intra-source OBJECT column references.

    For many-to-one fields, infers source_column/target_column from naming
    conventions (e.g. breedName → breed.name). A field that names no join column -- a nested
    object with no key scalar beside it, or a list whose key lives on the target side -- offers
    no relationship: a relationship joins on columns (rel_repo.RelationshipWithoutColumns), and
    the nested object is read as its own column. A field offered as a relationship is not also
    a column (REQ-1929): it leaves the table's columns, so the relationship never hides one.
    A relationship is offered only to a table mapped in full here (``only``, as map_schema
    takes it): a table read on its own, for the picker or for registration, keeps the nested
    object as a column, and a relationship is stored once both its tables are registered.
    """
    relationships = []
    for table in tables:
        src_scalars = {c["name"] for c in (table.get("columns") or []) if c.get("type") != "jsonb"}
        kept: list[dict] = []
        for col in table.get("columns") or []:
            kept.append(col)
            gql_type = col.get("gql_object_type")
            if not gql_type or gql_type not in queryable_type_names:
                continue
            target_table = type_to_table.get(gql_type)
            if not target_table or target_table == table["name"]:
                continue
            if only is not None and target_table not in only:
                continue  # its target is not mapped here: no relationship is offered to it
            if col.get("gql_is_list"):
                continue  # its key lives on the target side: no column of this table joins
            src_col, tgt_col = _infer_fk_columns(col["name"], gql_type, src_scalars, types)
            if not src_col:
                continue  # no key scalar beside the nested object: nothing to join on
            kept.pop()  # REQ-1929: offered as a relationship, so not a column too
            rel_id = f"{REMOTE_OFFERED_PREFIX}{table['source_id']}__{table['name']}__{col['name']}"
            relationships.append(
                {
                    "id": rel_id,
                    # Each end names its table as it is registered (apply_sql_name, as
                    # _upsert_tables_to_semantic_layer lands it), not by its GraphQL field name:
                    # "assignmentsByEmployee" is registered as "assignments_by_employee".
                    "source_table_id": apply_sql_name(table["name"]),
                    "target_table_id": apply_sql_name(target_table),
                    # The columns are named as they are registered (apply_sql_name): FK/PK
                    # marking in rel_repo.upsert matches them against the registered column
                    # names, so a camelCase GQL field (breedName) must become breed_name here.
                    "source_column": apply_sql_name(src_col),
                    "target_column": apply_sql_name(tgt_col),
                    "cardinality": "many-to-one",
                    "remote_managed": True,
                }
            )
        if table.get("columns") is not None:
            table["columns"] = kept
    return relationships


def _qualify_name(namespace: str, field_name: str) -> str:  # REQ-312
    """Return namespace__field_name or field_name when namespace is empty."""
    return f"{namespace}__{field_name}" if namespace else field_name


def _build_args_list(field: dict) -> list[dict]:
    """Build the arguments list for a function entry from a GQL field."""
    return [
        {
            "name": a["name"],
            "type": _gql_to_provisa_type(a["type"]),
            "description": a.get("description") or None,
        }
        for a in (field.get("args") or [])
    ]


def _build_query_function_return_schema(
    field: dict,
    ret_kind: str,
    ret_name: str,
    types: list[dict],
) -> list[dict]:
    """Return the return_schema list for a query field treated as a function."""
    if ret_kind == "OBJECT" and ret_name:
        obj_type = _find_type(types, ret_name)
        return _build_return_schema((obj_type or {}).get("fields") or [])
    return [{"name": "value", "type": _gql_to_column_type(field["type"])}]


def _make_function_entry(
    field: dict,
    namespace: str,
    source_id: str,
    domain_id: str,
    return_schema: list[dict],
) -> dict:
    """Assemble a tracked-function dict from a GQL field."""
    return {
        "name": _qualify_name(namespace, field["name"]),
        "field_name": field["name"],
        "source_id": source_id,
        "arguments": _build_args_list(field),
        "return_schema": return_schema,
        "domain_id": domain_id,
        "description": field.get("description") or None,
    }


def _is_query_field_function(ret_kind: str, override: str) -> bool:
    """Return True when a query field should be mapped as a function, not a table."""
    return override == "mutation" or (ret_kind != "OBJECT" and override != "query")


def _map_query_field_as_function(
    field: dict,
    namespace: str,
    source_id: str,
    domain_id: str,
    types: list[dict],
) -> dict:
    """Map a single query field to a tracked-function entry."""
    ret_kind, ret_name = _unwrap_type(field["type"])
    return_schema = _build_query_function_return_schema(field, ret_kind, ret_name, types)
    return _make_function_entry(field, namespace, source_id, domain_id, return_schema)


def _map_query_field_as_table(  # REQ-308
    field: dict,
    namespace: str,
    source_id: str,
    domain_id: str,
    types: list[dict],
    max_object_depth: int,
    max_list_depth: int,
    max_list_items: int,
    only: set[str] | None = None,
) -> dict:
    """Map a single query field to a virtual-table entry. ``type_fields`` are all the fields of
    its type, those that are not columns (a relationship, a connection, one needing an argument)
    included: what the endpoint still has (REQ-1387)."""
    _, ret_name = _unwrap_type(field["type"])
    return_type = _find_type(types, ret_name)
    from provisa.compiler.naming import apply_sql_name as _apply_sql_name

    table_name = _qualify_name(namespace, field["name"])
    columns = (
        _build_columns(
            (return_type or {}).get("fields") or [],
            types,
            max_object_depth,
            max_list_depth,
            max_list_items,
        )
        if only is None or table_name in only
        else []
    )
    return {
        "name": table_name,
        "sql_name": _apply_sql_name(table_name),
        "field_name": field["name"],
        "gql_type_name": ret_name,
        "type_fields": [f["name"] for f in (return_type or {}).get("fields") or []],
        "source_id": source_id,
        "columns": columns,
        "domain_id": domain_id,
        "description": field.get("description") or (return_type or {}).get("description") or None,
        "required_args": _build_required_args(field),
        "optional_args": _build_optional_args(field),  # REQ-1986
        "pagination": detect_pagination_args(field.get("args") or []),
    }


def _map_connection_table(  # REQ-308
    root_field: dict,
    conn_field: dict | None,
    namespace: str,
    source_id: str,
    domain_id: str,
    types: list[dict],
    max_object_depth: int,
    max_list_depth: int,
    max_list_items: int,
    only: set[str] | None = None,
) -> dict | None:
    """Map a Relay connection to a table whose rows are the connection's nodes.

    ``conn_field`` is None when the root query field returns the connection itself
    (``securityAdvisories``); otherwise it is a connection field on the object the root field
    returns (``repository`` -> ``issues``), and the table takes the root field's required
    arguments as its own. ``rows_path`` is the walk from the root field's value to the rows.
    None when the field is not a connection.
    """
    holder = conn_field or root_field
    _, conn_name = _unwrap_type(holder["type"])
    rows = _connection_rows(_find_type(types, conn_name), types)
    arg_names = {a["name"] for a in holder.get("args") or []}
    if rows is None or not {"first", "after"} <= arg_names:
        return None  # not a connection of rows, or one that cannot be read page by page
    rows_path, node_name = rows
    node_type = _find_type(types, node_name) or {}
    from provisa.compiler.naming import apply_sql_name as _apply_sql_name

    if conn_field is None:
        field_name = root_field["name"]
    else:
        field_name = root_field["name"] + conn_field["name"][0].upper() + conn_field["name"][1:]
    table_name = _qualify_name(namespace, field_name)
    return {
        "name": table_name,
        "sql_name": _apply_sql_name(table_name),
        "field_name": root_field["name"],
        "gql_type_name": node_name,
        "type_fields": [f["name"] for f in node_type.get("fields") or []],
        "source_id": source_id,
        "columns": _build_columns(
            node_type.get("fields") or [], types, max_object_depth, max_list_depth, max_list_items
        )
        if only is None or table_name in only
        else [],
        "domain_id": domain_id,
        "description": holder.get("description") or node_type.get("description") or None,
        "required_args": _build_required_args(root_field),
        "optional_args": _build_optional_args(root_field),  # REQ-1986
        "pagination": detect_pagination_args(holder.get("args") or []),
        "rows_path": ([conn_field["name"]] if conn_field else []) + rows_path,
    }


def _map_child_connection_tables(  # REQ-308
    root_field: dict,
    namespace: str,
    source_id: str,
    domain_id: str,
    types: list[dict],
    max_object_depth: int,
    max_list_depth: int,
    max_list_items: int,
    only: set[str] | None = None,
) -> list[dict]:
    """One table per connection on the single object a root field returns (``repository`` ->
    ``repositoryIssues``, ``repositoryPullRequests``, ...). A connection that itself needs an
    argument is left out, as is any connection under a root field returning a list."""
    if _is_list_type(root_field["type"]):
        return []
    _, ret_name = _unwrap_type(root_field["type"])
    tables = []
    for f in (_find_type(types, ret_name) or {}).get("fields") or []:
        if _build_required_args(f):
            continue
        table = _map_connection_table(
            root_field,
            f,
            namespace,
            source_id,
            domain_id,
            types,
            max_object_depth,
            max_list_depth,
            max_list_items,
            only,
        )
        if table is not None:
            tables.append(table)
    return tables


def _type_has_list(type_ref: dict) -> bool:
    """Whether a type reference is LIST-wrapped (through any NON_NULL wrappers)."""
    while type_ref.get("kind") in ("NON_NULL", "LIST"):
        if type_ref.get("kind") == "LIST":
            return True
        type_ref = type_ref.get("ofType") or {}
    return False


def _mutation_return_leaves(field: dict, types: list[dict]) -> tuple[list[str], set[str]]:
    """Object leaf types a mutation's return type exposes, and which are list-valued (REQ-871).

    Walks a payload type's fields (unwrapping NON_NULL/LIST) collecting OBJECT leaves and
    marking LIST-valued ones as changed-records collections; scalar/stats fields are ignored.
    When the return type is itself an OBJECT (no payload wrapper), that type is the leaf.
    """
    ret_kind, ret_name = _unwrap_type(field["type"])
    leaves: list[str] = []
    list_valued: set[str] = set()
    # The return type may BE the table object directly (e.g. createUser: User) ...
    if ret_kind == "OBJECT" and ret_name:
        leaves.append(ret_name)
    # ... or be a payload wrapper whose object-typed fields point at the table(s).
    return_type = _find_type(types, ret_name) if ret_name else None
    for f in (return_type or {}).get("fields") or []:
        k, n = _unwrap_type(f["type"])
        if k == "OBJECT" and n:
            leaves.append(n)
            if _type_has_list(f["type"]):
                list_valued.add(n)
    return leaves, list_valued


def _mutation_input_stem(field: dict) -> str:
    """Type name of the mutation's first non-scalar (input-object) argument, for stem matching."""
    for arg in field.get("args") or []:
        kind, name = _unwrap_type(arg.get("type") or {})
        if kind in ("INPUT_OBJECT", "OBJECT") and name:
            return name
    return ""


def _map_mutation_field(  # REQ-308, REQ-871
    field: dict,
    namespace: str,
    source_id: str,
    domain_id: str,
    types: list[dict],
    type_to_table: dict[str, str] | None = None,
    table_names: list[str] | None = None,
) -> dict:
    """Map a single mutation field to a tracked-function entry.

    Attaches non-binding ``suggested_associations`` (REQ-871): ranked (table, score, reason)
    hints for which table this mutation likely writes. Hints only — nothing is bound here and
    no role is assigned: a steward confirms, and assigns the command's roles when registering it.
    """
    ret_kind, ret_name = _unwrap_type(field["type"])
    return_type = _find_type(types, ret_name) if ret_kind == "OBJECT" else None
    return_schema = (
        _build_return_schema((return_type or {}).get("fields") or []) if return_type else []
    )
    entry = _make_function_entry(field, namespace, source_id, domain_id, return_schema)

    from provisa.security.association_suggester import suggest_graphql

    leaves, list_valued = _mutation_return_leaves(field, types)
    candidates = suggest_graphql(
        return_leaf_types=leaves,
        list_valued_types=list_valued,
        type_to_table=type_to_table or {},
        op_name=field["name"],
        input_type_stem=_mutation_input_stem(field),
        table_names=table_names or [],
    )
    entry["suggested_associations"] = [
        {"table": c.table, "score": c.score, "reason": c.reason} for c in candidates
    ]
    return entry


def _collect_queryable_types(
    query_type: dict | None,
    namespace: str,
) -> tuple[set[str], dict[str, str]]:
    """Collect queryable GQL type names and their preferred table name mapping.

    Prefers no-required-arg fields so join targets can be bulk-fetched.
    """
    queryable_type_names: set[str] = set()
    type_to_table: dict[str, str] = {}
    for field in (query_type or {}).get("fields") or []:
        _, ret_name = _unwrap_type(field["type"])
        if ret_name:
            queryable_type_names.add(ret_name)
            tname = _qualify_name(namespace, field["name"])
            has_required = bool(_build_required_args(field))
            if ret_name not in type_to_table or has_required is False:
                type_to_table[ret_name] = tname
    return queryable_type_names, type_to_table


def _offers_columns(type_def: dict | None, types: list[dict]) -> bool:
    """Whether a root field's type has a field :func:`_build_columns` makes a column of: one
    selected bare (no required argument) that is not a connection. A scalar or enum root field
    is its own column."""
    if type_def is None or type_def.get("fields") is None:
        return True
    for f in type_def["fields"]:
        if _build_required_args(f):
            continue
        kind, name = _unwrap_type(f["type"])
        if kind in _COMPOSITE_KINDS and _is_connection(_find_type(types, name)):
            continue
        return True
    return False


def _process_query_fields(
    query_type: dict | None,
    namespace: str,
    source_id: str,
    domain_id: str,
    types: list[dict],
    field_overrides: dict[str, str],
    max_object_depth: int,
    max_list_depth: int,
    max_list_items: int,
    only: set[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Partition query fields into tables and functions."""
    tables: list[dict] = []
    children: list[dict] = []  # tables derived from a connection under a root field
    functions: list[dict] = []
    for field in (query_type or {}).get("fields") or []:
        override = field_overrides.get(field["name"], "").lower()
        ret_kind, _ = _unwrap_type(field["type"])
        if _is_query_field_function(ret_kind, override):
            functions.append(
                _map_query_field_as_function(field, namespace, source_id, domain_id, types)
            )
            continue
        shape = (namespace, source_id, domain_id, types)
        depths = (max_object_depth, max_list_depth, max_list_items, only)
        _, ret_name = _unwrap_type(field["type"])
        if _is_connection(_find_type(types, ret_name)):
            # A root connection is a table of its nodes; one whose nodes are a union has no
            # columns to offer and is not a table.
            connection = _map_connection_table(field, None, *shape, *depths)
            if connection is not None:
                tables.append(connection)
            continue
        if _offers_columns(_find_type(types, ret_name), types):
            # A type whose every field is a connection, or needs an argument, has no columns
            # to offer and is not a table; its connections still are (Shopify's taxonomy).
            tables.append(_map_query_field_as_table(field, *shape, *depths))
        derived = _map_child_connection_tables(field, *shape, *depths)
        tables.extend(derived)
        children.extend(derived)
    # A child connection's derived name never displaces a root field of the same name. The
    # tables keep the schema's order: the Register Table picker lists them as given, and a root
    # connection moved below every plain table reads as missing.
    child_ids = {id(t) for t in children}
    root_names = {t["name"] for t in tables if id(t) not in child_ids}
    seen: set[str] = set()
    unique = []
    for t in tables:
        if t["name"] in seen or (id(t) in child_ids and t["name"] in root_names):
            continue
        seen.add(t["name"])
        unique.append(t)
    return unique, functions


def _process_mutation_fields(
    mutation_type: dict | None,
    namespace: str,
    source_id: str,
    domain_id: str,
    types: list[dict],
    type_to_table: dict[str, str] | None = None,
    table_names: list[str] | None = None,
) -> list[dict]:
    """Map all mutation fields to tracked-function entries."""
    return [
        _map_mutation_field(
            field, namespace, source_id, domain_id, types, type_to_table, table_names
        )
        for field in (mutation_type or {}).get("fields") or []
    ]


def map_schema(  # REQ-308, REQ-312, REQ-313
    schema: dict,
    namespace: str,
    source_id: str,
    domain_id: str = "",
    max_object_depth: int = 5,
    max_list_depth: int = 2,
    max_list_items: int = 100,
    field_overrides: dict[str, str] | None = None,
    only: set[str] | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Map __schema to (virtual_tables, tracked_functions, relationships).

    ``only`` names the tables wanted in full. Every table is still returned, so a caller can list
    what the schema offers, but a table not named comes back with no columns -- walking the
    columns is nearly all of the work on a large schema. None maps every table in full.

    Names use the GQL field name directly; source_id provides disambiguation.
    Query fields with OBJECT return type → virtual tables.
    Mutation fields → tracked functions with return_schema.
    Non-scalar leaf types → jsonb column (REQ-306 scope).
    Intra-source relationships detected via object references and scalar FK naming.
    """
    types: list[dict] = schema.get("types", [])
    query_type_name = (schema.get("queryType") or {}).get("name", "Query")
    mutation_type_name = (schema.get("mutationType") or {}).get("name")

    query_type = _find_type(types, query_type_name)
    mutation_type = _find_type(types, mutation_type_name) if mutation_type_name else None

    queryable_type_names, type_to_table = _collect_queryable_types(query_type, namespace)

    _overrides = field_overrides or {}
    tables, functions = _process_query_fields(
        query_type,
        namespace,
        source_id,
        domain_id,
        types,
        _overrides,
        max_object_depth,
        max_list_depth,
        max_list_items,
        only,
    )
    functions.extend(
        _process_mutation_fields(
            mutation_type,
            namespace,
            source_id,
            domain_id,
            types,
            type_to_table,
            [t["name"] for t in tables],
        )
    )

    relationships = _detect_relationships(tables, types, queryable_type_names, type_to_table, only)
    return tables, functions, relationships
