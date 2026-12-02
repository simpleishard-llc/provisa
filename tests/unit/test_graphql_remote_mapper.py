# Copyright (c) 2026 Kenneth Stott
# Canary: 28ffa9ec-6b6e-4da6-9c5b-0816ef0597e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for graphql_remote mapper (REQ-308, REQ-312)."""

from provisa.graphql_remote.mapper import (
    detect_pagination_args,
    _gql_to_provisa_type,
    _unwrap_type,
    map_schema,
)


def _make_schema(query_fields=None, mutation_fields=None, extra_types=None):
    types = []
    if query_fields is not None:
        types.append({"kind": "OBJECT", "name": "Query", "fields": query_fields})
    if mutation_fields is not None:
        types.append({"kind": "OBJECT", "name": "Mutation", "fields": mutation_fields})
    if extra_types:
        types.extend(extra_types)
    return {
        "queryType": {"name": "Query"} if query_fields is not None else None,
        "mutationType": {"name": "Mutation"} if mutation_fields is not None else None,
        "types": types,
    }


def _scalar_type(name):
    return {"kind": "SCALAR", "name": name, "ofType": None}


def _object_type(name):
    return {"kind": "OBJECT", "name": name, "ofType": None}


def _list_of_object(name):
    return {"kind": "LIST", "name": None, "ofType": _object_type(name)}


def _non_null(inner):
    return {"kind": "NON_NULL", "name": None, "ofType": inner}


# --- _unwrap_type tests ---


def test_unwrap_scalar():
    t = _scalar_type("String")
    assert _unwrap_type(t) == ("SCALAR", "String")


def test_unwrap_non_null_scalar():
    t = _non_null(_scalar_type("Int"))
    assert _unwrap_type(t) == ("SCALAR", "Int")


def test_unwrap_list_of_object():
    t = _list_of_object("User")
    assert _unwrap_type(t) == ("OBJECT", "User")


def test_unwrap_non_null_list_of_object():
    t = _non_null(_list_of_object("User"))
    assert _unwrap_type(t) == ("OBJECT", "User")


# --- _gql_to_provisa_type tests ---


def test_scalar_string_maps_to_text():
    assert _gql_to_provisa_type(_scalar_type("String")) == "text"


def test_scalar_id_maps_to_text():
    assert _gql_to_provisa_type(_scalar_type("ID")) == "text"


def test_scalar_int_maps_to_integer():
    assert _gql_to_provisa_type(_scalar_type("Int")) == "integer"


def test_scalar_float_maps_to_numeric():
    assert _gql_to_provisa_type(_scalar_type("Float")) == "numeric"


def test_scalar_boolean_maps_to_boolean():
    assert _gql_to_provisa_type(_scalar_type("Boolean")) == "boolean"


def test_unknown_scalar_maps_to_text():
    assert _gql_to_provisa_type(_scalar_type("DateTime")) == "text"


def test_object_type_maps_to_jsonb():
    assert _gql_to_provisa_type(_object_type("User")) == "jsonb"


def test_non_null_object_maps_to_jsonb():
    assert _gql_to_provisa_type(_non_null(_object_type("User"))) == "jsonb"


# --- map_schema tests ---


def test_query_field_with_scalar_fields_produces_virtual_table():
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [
            {"name": "id", "type": _scalar_type("ID")},
            {"name": "name", "type": _scalar_type("String")},
            {"name": "age", "type": _scalar_type("Int")},
        ],
    }
    schema = _make_schema(
        query_fields=[{"name": "users", "type": _list_of_object("User"), "args": []}],
        extra_types=[user_type],
    )
    tables, functions, _ = map_schema(schema, "myns", "src1")
    assert len(tables) == 1
    t = tables[0]
    assert t["name"] == "myns__users"
    assert t["field_name"] == "users"
    assert t["source_id"] == "src1"
    cols = {c["name"]: c["type"] for c in t["columns"]}
    assert cols["id"] == "text"
    assert cols["name"] == "text"
    assert cols["age"] == "integer"


def test_mutation_gets_association_suggestion_via_return_type():  # REQ-871
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [{"name": "id", "type": _scalar_type("ID")}],
    }
    schema = _make_schema(
        query_fields=[{"name": "users", "type": _list_of_object("User"), "args": []}],
        mutation_fields=[
            {
                "name": "createUser",
                "type": _object_type("User"),  # returns the User object
                "args": [{"name": "input", "type": _non_null(_object_type("UserInput"))}],
            }
        ],
        extra_types=[user_type],
    )
    _tables, functions, _ = map_schema(schema, "myns", "src1")
    fn = next(f for f in functions if f["field_name"] == "createUser")
    sugg = fn["suggested_associations"]
    assert sugg[0]["table"] == "myns__users"  # return type User → users table
    assert sugg[0]["score"] == 1.0
    # Hints only — nothing is bound to writable_by by the suggester (REQ-871/867).
    assert fn.get("writable_by", []) == []


def test_mutation_with_no_matching_table_has_empty_suggestions():  # REQ-871
    schema = _make_schema(
        query_fields=[],
        mutation_fields=[{"name": "sendTelemetry", "type": _scalar_type("Boolean"), "args": []}],
    )
    _tables, functions, _ = map_schema(schema, "ns", "src1")
    fn = next(f for f in functions if f["field_name"] == "sendTelemetry")
    assert fn["suggested_associations"] == []  # false negative, not an error


def test_namespace_prefix_applied():
    user_type = {
        "kind": "OBJECT",
        "name": "Product",
        "fields": [{"name": "sku", "type": _scalar_type("String")}],
    }
    schema = _make_schema(
        query_fields=[{"name": "products", "type": _object_type("Product"), "args": []}],
        extra_types=[user_type],
    )
    tables, _, _rels = map_schema(schema, "shop", "src2")
    assert tables[0]["name"] == "shop__products"


def test_non_scalar_nested_field_becomes_jsonb():
    address_type = {
        "kind": "OBJECT",
        "name": "Address",
        "fields": [{"name": "city", "type": _scalar_type("String")}],
    }
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [
            {"name": "id", "type": _scalar_type("ID")},
            {"name": "address", "type": _object_type("Address")},
        ],
    }
    schema = _make_schema(
        query_fields=[{"name": "users", "type": _object_type("User"), "args": []}],
        extra_types=[user_type, address_type],
    )
    tables, _, _rels = map_schema(schema, "ns", "src3")
    cols = {c["name"]: c["type"] for c in tables[0]["columns"]}
    assert cols["address"] == "jsonb"
    assert cols["id"] == "text"


def test_object_column_gets_gql_selection():
    """OBJECT-typed columns must include gql_selection for proper nested GQL query."""
    address_type = {
        "kind": "OBJECT",
        "name": "Address",
        "fields": [{"name": "city", "type": _scalar_type("String")}],
    }
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [
            {"name": "id", "type": _scalar_type("ID")},
            {"name": "address", "type": _object_type("Address")},
        ],
    }
    schema = _make_schema(
        query_fields=[{"name": "users", "type": _object_type("User"), "args": []}],
        extra_types=[user_type, address_type],
    )
    tables, _, _ = map_schema(schema, "ns", "src3")
    col_map = {c["name"]: c for c in tables[0]["columns"]}
    assert "gql_selection" not in col_map["id"]
    assert col_map["address"]["gql_selection"] == "address { city }"


def test_deeply_nested_object_gql_selection():
    """Nested OBJECT within OBJECT gets recursive selection."""
    breed_type = {
        "kind": "OBJECT",
        "name": "Breed",
        "fields": [{"name": "name", "type": _scalar_type("String")}],
    }
    assignment_type = {
        "kind": "OBJECT",
        "name": "Assignment",
        "fields": [
            {"name": "id", "type": _scalar_type("ID")},
            {"name": "animalBreed", "type": _object_type("Breed")},
        ],
    }
    employee_type = {
        "kind": "OBJECT",
        "name": "Employee",
        "fields": [
            {"name": "firstName", "type": _scalar_type("String")},
            {"name": "assignments", "type": _object_type("Assignment")},
        ],
    }
    schema = _make_schema(
        query_fields=[{"name": "employees", "type": _list_of_object("Employee"), "args": []}],
        extra_types=[employee_type, assignment_type, breed_type],
    )
    tables, _, _ = map_schema(schema, "s", "src")
    col_map = {c["name"]: c for c in tables[0]["columns"]}
    assert col_map["assignments"]["gql_selection"] == "assignments { id animalBreed { name } }"


def test_empty_query_type_no_tables():
    schema = _make_schema(query_fields=[])
    tables, functions, _ = map_schema(schema, "ns", "src")
    assert tables == []
    assert functions == []


def test_multiple_query_fields_produce_multiple_tables():
    type_a = {
        "kind": "OBJECT",
        "name": "TypeA",
        "fields": [{"name": "x", "type": _scalar_type("Int")}],
    }
    type_b = {
        "kind": "OBJECT",
        "name": "TypeB",
        "fields": [{"name": "y", "type": _scalar_type("String")}],
    }
    schema = _make_schema(
        query_fields=[
            {"name": "things_a", "type": _object_type("TypeA"), "args": []},
            {"name": "things_b", "type": _object_type("TypeB"), "args": []},
        ],
        extra_types=[type_a, type_b],
    )
    tables, _, _rels = map_schema(schema, "ns", "src")
    assert len(tables) == 2
    names = {t["name"] for t in tables}
    assert "ns__things_a" in names
    assert "ns__things_b" in names


def test_scalar_query_fields_are_skipped():
    """Top-level query fields with scalar return type should not produce tables."""
    schema = _make_schema(
        query_fields=[{"name": "ping", "type": _scalar_type("String"), "args": []}],
    )
    tables, _, _rels = map_schema(schema, "ns", "src")
    assert tables == []


def test_mutation_field_produces_tracked_function():
    result_type = {
        "kind": "OBJECT",
        "name": "CreateUserResult",
        "fields": [
            {"name": "id", "type": _scalar_type("ID")},
            {"name": "ok", "type": _scalar_type("Boolean")},
        ],
    }
    schema = _make_schema(
        query_fields=[],
        mutation_fields=[
            {
                "name": "createUser",
                "type": _object_type("CreateUserResult"),
                "args": [
                    {"name": "name", "type": _scalar_type("String")},
                    {"name": "age", "type": _scalar_type("Int")},
                ],
            }
        ],
        extra_types=[result_type],
    )
    _, functions, _rels = map_schema(schema, "api", "src")
    assert len(functions) == 1
    fn = functions[0]
    assert fn["name"] == "api__createUser"
    assert fn["field_name"] == "createUser"
    args = {a["name"]: a["type"] for a in fn["arguments"]}
    assert args["name"] == "text"
    assert args["age"] == "integer"
    rs = {r["name"]: r["type"] for r in fn["return_schema"]}
    assert rs["id"] == "text"
    assert rs["ok"] == "boolean"


def test_domain_id_propagated():
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [{"name": "id", "type": _scalar_type("ID")}],
    }
    schema = _make_schema(
        query_fields=[{"name": "users", "type": _object_type("User"), "args": []}],
        extra_types=[user_type],
    )
    tables, _, _rels = map_schema(schema, "ns", "src", domain_id="dom-1")
    assert tables[0]["domain_id"] == "dom-1"


def test_no_mutation_type_no_functions():
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [{"name": "id", "type": _scalar_type("ID")}],
    }
    schema = _make_schema(
        query_fields=[{"name": "users", "type": _object_type("User"), "args": []}],
        extra_types=[user_type],
    )
    # no mutation_fields → mutationType is None
    _, functions, _rels = map_schema(schema, "ns", "src")
    assert functions == []


# --- detect_pagination_args tests ---


def _arg(name):
    return {"name": name, "type": _scalar_type("Int")}


def test_detect_first_arg():
    assert detect_pagination_args([_arg("first"), _arg("offset")])["limit_arg"] == "first"


def test_detect_limit_arg_when_no_first():
    assert detect_pagination_args([_arg("limit"), _arg("offset")])["limit_arg"] == "limit"


def test_first_takes_priority_over_limit():
    assert detect_pagination_args([_arg("first"), _arg("limit")])["limit_arg"] == "first"


def test_detect_offset_arg():
    assert detect_pagination_args([_arg("first"), _arg("offset")])["offset_arg"] == "offset"


def test_detect_cursor_arg():
    assert detect_pagination_args([_arg("first"), _arg("after")])["cursor_arg"] == "after"


def test_no_pagination_args():
    result = detect_pagination_args([_arg("filter")])
    assert result["limit_arg"] is None
    assert result["offset_arg"] is None
    assert result["cursor_arg"] is None


def test_empty_args_list():
    result = detect_pagination_args([])
    assert result == {
        "limit_arg": None,
        "offset_arg": None,
        "cursor_arg": None,
        "cursor_type": None,
    }


def test_pagination_stored_on_table():
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [{"name": "id", "type": _scalar_type("ID")}],
    }
    schema = _make_schema(
        query_fields=[
            {
                "name": "users",
                "type": _list_of_object("User"),
                "args": [_arg("first"), _arg("offset")],
            }
        ],
        extra_types=[user_type],
    )
    tables, _, _ = map_schema(schema, "ns", "src")
    pg = tables[0]["pagination"]
    assert pg["limit_arg"] == "first"
    assert pg["offset_arg"] == "offset"


def test_pagination_none_when_no_args():
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [{"name": "id", "type": _scalar_type("ID")}],
    }
    schema = _make_schema(
        query_fields=[{"name": "users", "type": _list_of_object("User"), "args": []}],
        extra_types=[user_type],
    )
    tables, _, _ = map_schema(schema, "ns", "src")
    pg = tables[0]["pagination"]
    assert pg["limit_arg"] is None
    assert pg["offset_arg"] is None


def test_a_table_records_its_optional_arguments_as_well_as_its_required_ones():
    # REQ-1986: every argument is a parameter of the table, so a steward can make an optional one
    # required; the page arguments Provisa sends itself are not the caller's.
    user_type = {
        "kind": "OBJECT",
        "name": "User",
        "fields": [{"name": "id", "type": _scalar_type("ID")}],
    }
    org = {
        "name": "org",
        "type": {"kind": "NON_NULL", "name": None, "ofType": _scalar_type("String")},
    }
    schema = _make_schema(
        query_fields=[
            {
                "name": "users",
                "type": _list_of_object("User"),
                "args": [org, _arg("status"), _arg("first"), _arg("after")],
            }
        ],
        extra_types=[user_type],
    )
    tables, _, _ = map_schema(schema, "ns", "src")
    assert [a["name"] for a in tables[0]["required_args"]] == ["org"]
    assert [a["name"] for a in tables[0]["optional_args"]] == ["status"]
