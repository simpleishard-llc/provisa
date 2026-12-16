# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e2f47-a1c3-4d69-9e0b-7c2d6f8a3e15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The GraphQL where filter offers Hasura v2's comparison operators beyond eq ... ilike (REQ-2398):
_nin, the pattern operators, jsonb's containment and key tests, and an array's containment, each
typed by its column and compiled to the PostgreSQL predicate, which every engine writes exactly
or refuses by name (REQ-2236)."""

# Requirements: REQ-2398

from __future__ import annotations

import duckdb
import pytest
from graphql import GraphQLList, GraphQLNonNull, get_named_type, parse, validate

from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.stage2 import build_governance_context
from provisa.transpiler.transpile import transpile
from tests.sql_text import apply_governance, lower_to_catalog_physical, validate_sql

ROLE = {"id": "clerk", "capabilities": ["query_development"], "domain_access": ["*"]}

_PATTERNS = ("nlike", "nilike", "similar", "nsimilar", "regex", "iregex", "nregex", "niregex")
_JSONB = ("contains", "contained_in", "has_key", "has_keys_any", "has_keys_all")


def _table(convention: str | None = None) -> dict:
    columns = [
        {"column_name": "id", "visible_to": ["clerk"]},
        {"column_name": "name", "visible_to": ["clerk"]},
        {"column_name": "doc", "visible_to": ["clerk"]},
        {
            "column_name": "tags",
            "visible_to": ["clerk"],
            "native_type": "text[]",
            "array_depth": 1,
            "element_type": "text",
        },
        {
            "column_name": "scores",
            "visible_to": ["clerk"],
            "native_type": "integer[]",
            "array_depth": 1,
            "element_type": "integer",
        },
        # REQ-2171: an array of a subtype, held as an array of its base, text
        {
            "column_name": "hosts",
            "visible_to": ["clerk"],
            "native_type": "inet[]",
            "native_platform": "postgresql",
            "array_depth": 1,
            "element_type": "text",
        },
        # REQ-2398: PostgreSQL's arrays of an enum and of a composite, no typed array
        {
            "column_name": "moods",
            "visible_to": ["clerk"],
            "native_type": "bench_mood[]",
            "native_platform": "postgresql",
        },
        {
            "column_name": "pairs",
            "visible_to": ["clerk"],
            "native_type": "bench_pair[]",
            "native_platform": "postgresql",
        },
    ]
    return {
        "id": 1,
        "source_id": "pg",
        "domain_id": "shop",
        "schema_name": "public",
        "table_name": "items",
        "gql_naming_convention": convention,
        "columns": columns,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


_TYPES = [
    ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
    ColumnMetadata(column_name="name", data_type="varchar", is_nullable=True),
    ColumnMetadata(column_name="doc", data_type="jsonb", is_nullable=True),
    # REQ-1965: a natively array column is registered as json, its array in its hidden attributes.
    ColumnMetadata(column_name="tags", data_type="json", is_nullable=True, native_type="text[]"),
    ColumnMetadata(
        column_name="scores", data_type="json", is_nullable=True, native_type="integer[]"
    ),
    ColumnMetadata(column_name="hosts", data_type="json", is_nullable=True, native_type="inet[]"),
    ColumnMetadata(
        column_name="moods", data_type="json", is_nullable=True, native_type="bench_mood[]"
    ),
    ColumnMetadata(
        column_name="pairs", data_type="json", is_nullable=True, native_type="bench_pair[]"
    ),
]


def _schema_input(convention: str | None = None) -> SchemaInput:
    return SchemaInput(
        tables=[_table(convention)],
        relationships=[],
        column_types={1: _TYPES},
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"pg": "postgresql"},
    )


@pytest.fixture(scope="module")
def model():
    si = _schema_input()
    schema, ctx = generate_schema(si), build_context(si)
    tables = si.tables
    gov = build_governance_context("clerk", RLSContext(rules={}), {}, ctx, tables, ROLE, [])
    return schema, ctx, gov, tables


def _where_fields(schema, type_name: str = "items") -> dict:
    where = schema.query_type.fields[type_name].args["where"].type
    return get_named_type(where).fields


# --- schema ---------------------------------------------------------------------------------


def test_a_string_column_offers_every_pattern_operator_and_nin(model):
    string_filter = get_named_type(_where_fields(model[0])["name"].type)
    for op in (*_PATTERNS, "nin"):
        assert op in string_filter.fields, op
    for op in _PATTERNS:
        assert get_named_type(string_filter.fields[op].type).name == "String"
    nin = string_filter.fields["nin"].type
    assert isinstance(nin, GraphQLList) and isinstance(nin.of_type, GraphQLNonNull)


def test_an_int_column_offers_nin_of_ints(model):
    nin = get_named_type(_where_fields(model[0])["id"].type).fields["nin"].type
    assert isinstance(nin, GraphQLList) and get_named_type(nin).name == "Int"


def test_a_jsonb_column_offers_containment_and_key_tests(model):
    jsonb = get_named_type(_where_fields(model[0])["doc"].type)
    assert set(_JSONB) <= set(jsonb.fields)
    assert get_named_type(jsonb.fields["contains"].type).name == "JSON"
    assert get_named_type(jsonb.fields["contained_in"].type).name == "JSON"
    assert get_named_type(jsonb.fields["has_key"].type).name == "String"
    for op in ("has_keys_any", "has_keys_all"):
        keys = jsonb.fields[op].type
        assert isinstance(keys, GraphQLList) and get_named_type(keys).name == "String"


def test_a_jsonb_column_offers_equality_of_a_json_value(model):
    jsonb = get_named_type(_where_fields(model[0])["doc"].type)
    for op in ("eq", "neq"):
        assert get_named_type(jsonb.fields[op].type).name == "JSON"


@pytest.mark.parametrize(("column", "element"), [("tags", "String"), ("scores", "Int")])
def test_an_array_column_takes_a_list_of_its_element_type(model, column, element):
    array_filter = get_named_type(_where_fields(model[0])[column].type)
    for op in ("eq", "neq", "contains", "contained_in"):
        listed = array_filter.fields[op].type
        assert isinstance(listed, GraphQLList), op
        assert get_named_type(listed).name == element, op
    assert "has_key" not in array_filter.fields


_PRESETS = [("hasura_graphql", "hasura-default"), ("hasura_graphql_default", "graphql-default")]


@pytest.mark.parametrize(("preset", "conv"), _PRESETS)
def test_a_hasura_preset_offers_each_operator_by_hasuras_name(preset, conv):
    naming.configure(gql="apollo_graphql", sql="snake")
    si = _schema_input(preset)
    schema = generate_schema(si)
    select = naming.hasura_table_names(conv, "items").select
    fields = _where_fields(schema, select)
    string_ops = set(get_named_type(fields["name"].type).fields)
    jsonb_ops = set(get_named_type(fields["doc"].type).fields)
    array_ops = set(get_named_type(fields["tags"].type).fields)
    for op in (*_PATTERNS, "nin"):
        assert naming.hasura_operator(conv, op) in string_ops, op
    for op in _JSONB:
        assert naming.hasura_operator(conv, op) in jsonb_ops, op
    for op in ("eq", "neq", "contains", "contained_in"):
        assert naming.hasura_operator(conv, op) in array_ops, op


@pytest.mark.parametrize(
    ("spelling", "op"),
    [
        ("_nin", "nin"),
        ("_niregex", "niregex"),
        ("_contained_in", "contained_in"),
        ("_containedIn", "contained_in"),
        ("_has_keys_any", "has_keys_any"),
        ("_hasKeysAny", "has_keys_any"),
        ("_hasKeysAll", "has_keys_all"),
        ("_hasKey", "has_key"),
    ],
)
def test_each_hasura_spelling_is_the_operator_the_compiler_reads(spelling, op):
    assert naming.compiled_operator(spelling) == op


def test_a_hasura_default_query_compiles_each_operator():
    naming.configure(gql="apollo_graphql", sql="snake")
    si = _schema_input("hasura_graphql")
    schema, ctx = generate_schema(si), build_context(si)
    text = (
        '{ items(where: {name: {_nin: ["a"], _regex: "^a", _nsimilar: "b%"}, '
        'doc: {_has_keys_all: ["k"]}, scores: {_contained_in: [1, 2]}}) { id } }'
    )
    doc = parse(text)
    assert not validate(schema, doc)
    (compiled,) = compile_query(doc, ctx)
    sql = compiled.sql
    assert "NOT (" in sql and " IN (" in sql
    assert "~ '^a'" in sql
    assert "NOT " in sql and "~ '^(?:b.*)$'" in sql
    assert "?& CAST(ARRAY['k'] AS TEXT[])" in sql
    assert "ARRAYCONTAINED(" in sql and "AS INT[])" in sql


# --- SQL ------------------------------------------------------------------------------------


def _compiled(model, where: str):
    schema, ctx = model[0], model[1]
    (compiled,) = compile_query(
        parse_query(schema, f"{{ items(where: {where}) {{ id }} }}", ctx=ctx), ctx
    )
    return compiled


@pytest.mark.parametrize(
    ("where", "predicate"),
    [
        ('{name: {nlike: "a%"}}', 'NOT "name" LIKE $1'),
        ('{name: {nilike: "A%"}}', 'NOT LOWER("name") LIKE LOWER($1)'),
        # SIMILAR TO as PostgreSQL reads it: ~ of the ARE it writes of the pattern.
        ('{name: {similar: "(a|b)%"}}', "\"name\" ~ '^(?:(?:a|b).*)$'"),
        ('{name: {nsimilar: "(a|b)%"}}', "NOT \"name\" ~ '^(?:(?:a|b).*)$'"),
        ('{name: {regex: "^a"}}', "\"name\" ~ '^a'"),
        ('{name: {iregex: "^A"}}', "\"name\" ~* '^A'"),
        ('{name: {nregex: "^a"}}', "NOT \"name\" ~ '^a'"),
        ('{name: {niregex: "^A"}}', "NOT \"name\" ~* '^A'"),
        ("{id: {nin: [1, 2]}}", 'NOT ("id" IN ($1, $2))'),
        ("{id: {nin: []}}", "TRUE"),
        ("{doc: {contains: {a: 1}}}", '"doc" @> CAST(\'{"a":1}\' AS JSONB)'),
        # jsonb equality compares documents: of the value as jsonb, not of its text
        ("{doc: {eq: {a: 2, bb: 1}}}", '"doc" = CAST(\'{"a":2,"bb":1}\' AS JSONB)'),
        ("{doc: {neq: {a: 2}}}", '"doc" <> CAST(\'{"a":2}\' AS JSONB)'),
        ("{doc: {contained_in: {a: 1}}}", '"doc" <@ CAST(\'{"a":1}\' AS JSONB)'),
        ('{doc: {has_key: "a"}}', "\"doc\" ? 'a'"),
        ('{doc: {has_keys_any: ["a", "b"]}}', "\"doc\" ?| CAST(ARRAY['a', 'b'] AS TEXT[])"),
        ('{doc: {has_keys_all: ["a"]}}', "\"doc\" ?& CAST(ARRAY['a'] AS TEXT[])"),
        ('{tags: {contains: ["a"]}}', 'ARRAYCONTAINS("tags", CAST(ARRAY[$1] AS TEXT[]))'),
        (
            "{scores: {contained_in: [1, 2]}}",
            'ARRAYCONTAINED("scores", CAST(ARRAY[$1, $2] AS INT[]))',
        ),
        ("{scores: {contains: []}}", 'ARRAYCONTAINS("scores", CAST(ARRAY[] AS INT[]))'),
        # an array's equality, element by element in order: array_eq and array_ne
        ("{scores: {eq: [1, 2]}}", 'ARRAY_EQ("scores", CAST(ARRAY[$1, $2] AS INT[]))'),
        ('{tags: {neq: ["a"]}}', 'ARRAY_NE("tags", CAST(ARRAY[$1] AS TEXT[]))'),
        ("{scores: {eq: []}}", 'ARRAY_EQ("scores", CAST(ARRAY[] AS INT[]))'),
        # an array of a subtype is compared as its native array: inet[] has no = with text[]
        (
            '{hosts: {eq: ["192.168.1.5/24", "::1"]}}',
            'ARRAY_EQ("hosts", CAST(ARRAY[$1, $2] AS INET[]))',
        ),
    ],
)
def test_each_operator_compiles_to_its_postgresql_predicate(model, where, predicate):
    sql = _compiled(model, where).sql
    assert predicate in sql, sql


def test_a_jsonb_operator_on_a_text_column_is_refused_by_name(model):
    from provisa.compiler.sql_where import _compile_column_filter
    from provisa.compiler.params import ParamCollector
    from provisa.compiler.sql_nodes import col

    with pytest.raises(ValueError, match="'has_key' takes a jsonb column"):
        _compile_column_filter(col("name", "t0"), {"has_key": "a"}, ParamCollector(), "varchar")


@pytest.mark.parametrize("op", ["regex", "similar", "niregex"])
def test_a_pattern_on_a_virtual_column_is_refused_by_name(model, op):
    from provisa.compiler.sql_where import _compile_virtual_col_filter

    with pytest.raises(ValueError, match=f"operator '{op}' is not offered on a virtual column"):
        _compile_virtual_col_filter("items", {op: "x"})


def test_nin_nlike_and_nilike_answer_a_virtual_column(model):
    from provisa.compiler.sql_where import _compile_virtual_col_filter

    held = [
        b.this
        for b in _compile_virtual_col_filter("items", {"nin": ["x"], "nlike": "o%", "nilike": "I%"})
    ]
    assert held == [True, True, False]


# --- engines --------------------------------------------------------------------------------

_ROWS = [
    (1, "apple", '{"a": 1, "b": 2}', ["red", "green"], [1, 2]),
    (2, "Banana", '{"a": 2}', ["yellow"], [3]),
    (3, "cherry", '{"c": [1, 2]}', ["red"], [1, 2, 3]),
    (4, None, None, None, None),
]


@pytest.fixture(scope="module")
def duck():
    from provisa.federation.duckdb_pg_json import register

    con = duckdb.connect()
    register(con)
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    con.execute(
        "CREATE TABLE pg.public.items "
        "(id INTEGER, name VARCHAR, doc JSON, tags VARCHAR[], scores INTEGER[])"
    )
    for row in _ROWS:
        con.execute("INSERT INTO pg.public.items VALUES (?, ?, ?, ?, ?)", list(row))
    return con


def _ids(model, duck, where: str) -> list[int]:
    _schema, ctx, gov, tables = model
    compiled = _compiled(model, where)
    assert [v.code for v in validate_sql(compiled.sql, ctx, gov, ROLE, tables)] == []
    lowered = lower_to_catalog_physical(apply_governance(compiled.sql, gov), ctx)
    sql = transpile(lowered, "duckdb", generated=True)
    return sorted(r[0] for r in duck.execute(sql, list(compiled.params)).fetchall())


# Each operator's rows, as PostgreSQL answers its predicate over _ROWS.
@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ('{name: {nlike: "a%"}}', [2, 3]),
        ('{name: {nilike: "B%"}}', [1, 3]),
        ('{name: {similar: "(a|c)%"}}', [1, 3]),
        ('{name: {nsimilar: "(a|c)%"}}', [2]),
        ('{name: {regex: "an"}}', [2]),
        ('{name: {iregex: "^b"}}', [2]),
        ('{name: {nregex: "^a"}}', [2, 3]),
        ('{name: {niregex: "^B"}}', [1, 3]),
        ("{id: {nin: [1, 2]}}", [3, 4]),
        ("{id: {nin: []}}", [1, 2, 3, 4]),
        ("{name: {in: []}}", []),  # #412
        ("{_not: {name: {in: []}}}", [1, 2, 3, 4]),
        ('{_or: [{name: {in: []}}, {name: {eq: "apple"}}]}', [1]),
        ("{name: {eq: null}}", []),
        ("{doc: {contains: {a: 1}}}", [1]),
        ("{doc: {contained_in: {a: 2, b: 5}}}", [2]),
        ('{doc: {has_key: "a"}}', [1, 2]),
        ('{doc: {has_keys_any: ["b", "c"]}}', [1, 3]),
        ('{doc: {has_keys_all: ["a", "b"]}}', [1]),
        ('{tags: {contains: ["red"]}}', [1, 3]),
        ('{tags: {contained_in: ["red", "yellow"]}}', [2, 3]),
        ("{scores: {contains: [1, 2]}}", [1, 3]),
        ("{scores: {contained_in: [1, 2]}}", [1]),
        ("{scores: {contains: []}}", [1, 2, 3]),
        # equality is of the whole array, element by element in order; a NULL array is neither
        ("{scores: {eq: [1, 2]}}", [1]),
        ("{scores: {eq: [2, 1]}}", []),
        ("{scores: {eq: [1]}}", []),
        ("{scores: {eq: []}}", []),
        ("{scores: {neq: [1, 2]}}", [2, 3]),
        ('{tags: {eq: ["red", "green"]}}', [1]),
        ('{tags: {neq: ["red"]}}', [1, 2]),
    ],
)
def test_each_operator_answers_on_duckdb_as_postgresql_does(model, duck, where, expected):
    assert _ids(model, duck, where) == expected


@pytest.mark.parametrize("op", ["contains", "contained_in", "eq"])
def test_a_null_in_a_json_value_is_the_json_null(model, duck, op):
    """#413: as a variable's is."""
    duck.execute("BEGIN")
    try:
        duck.execute("INSERT INTO pg.public.items VALUES (5, NULL, '{\"a\":null}', NULL, NULL)")
        assert _ids(model, duck, f"{{doc: {{{op}: {{a: null}}}}}}") == [5]
    finally:
        duck.execute("ROLLBACK")


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ("{doc: {eq: {a: 2}}}", [2]),
        ("{doc: {eq: {b: 2.0, a: 1}}}", [1]),
        ("{doc: {eq: {c: [1, 2]}}}", [3]),
        ("{doc: {eq: {c: [2, 1]}}}", []),
        ("{doc: {neq: {a: 2}}}", [1, 3]),
        ("{_not: {doc: {eq: {a: 2}}}}", [1, 3]),
    ],
)
def test_a_jsonb_equality_compares_documents_not_texts(model, duck, where, expected):
    """#420: the stored documents are spaced, as _ROWS writes them."""
    assert _ids(model, duck, where) == expected


@pytest.mark.parametrize("engine", ["postgres", "trino", "snowflake", "bigquery", "tsql", "oracle"])
@pytest.mark.parametrize("op", ["in", "nin"])
def test_a_comparison_with_no_value_is_no_empty_list_on_any_engine(model, op, engine):
    """#412: IN () is no engine's SQL."""
    _schema, ctx, gov, _tables = model
    compiled = _compiled(model, f"{{id: {{{op}: []}}}}")
    sql = transpile(
        lower_to_catalog_physical(apply_governance(compiled.sql, gov), ctx), engine, generated=True
    )
    assert " IN " not in sql, sql
    assert compiled.params == []


@pytest.mark.parametrize(
    ("column", "op"),
    [
        ("id", "in"),
        ("id", "nin"),
        ("id", "is_null"),
        ("name", "nregex"),
        ("name", "nsimilar"),
        ("doc", "has_key"),
        ("doc", "has_keys_any"),
    ],
)
def test_a_null_no_comparison_can_take_is_refused_by_name(model, column, op):
    """#413: read as a list, a flag, a pattern or a key, a null would keep rows nobody asked for."""
    with pytest.raises(ValueError, match=f"operator '{op}' takes no null"):
        _compiled(model, f"{{{column}: {{{op}: null}}}}")


@pytest.mark.parametrize("op", ["eq", "neq", "like", "nlike", "ilike", "nilike"])
def test_a_virtual_column_compared_with_null_keeps_no_row(op):
    from provisa.compiler.sql_where import _compile_virtual_col_filter

    # Unknown, as a column's comparison with null is: its NOT keeps no row either.
    (held,) = _compile_virtual_col_filter("None", {op: None})
    assert held.sql("postgres") == "'None' = NULL"


@pytest.mark.parametrize("op", ["in", "nin"])
def test_a_virtual_column_takes_no_null_for_a_list(op):
    from provisa.compiler.sql_where import _compile_virtual_col_filter

    with pytest.raises(ValueError, match=f"operator '{op}' takes no null"):
        _compile_virtual_col_filter("items", {op: None})


@pytest.mark.parametrize(
    ("where", "name"),
    [
        ("{doc: {contains: {a: 1}}}", "jsonb_contains"),
        ('{doc: {has_key: "a"}}', "jsonb_exists"),
        ("{scores: {contained_in: [1]}}", "arraycontained"),
    ],
)
def test_an_engine_with_no_exact_form_refuses_the_operator_by_name(model, where, name):
    _schema, ctx, gov, _tables = model
    compiled = _compiled(model, where)
    lowered = lower_to_catalog_physical(apply_governance(compiled.sql, gov), ctx)
    with pytest.raises(Exception, match=rf"{name}\(\) has no form on trino"):
        transpile(lowered, "trino", generated=True)


@pytest.mark.parametrize(("op", "name"), [("eq", "array_eq"), ("neq", "array_ne")])
def test_an_arrays_equality_takes_each_engines_grid_form(model, op, name):
    """REQ-2236: array_eq and array_ne have a grid row per engine: Trino compares element by
    element with IS NOT DISTINCT FROM, an engine with no exact form refuses by name."""
    _schema, ctx, gov, _tables = model
    compiled = _compiled(model, f"{{scores: {{{op}: [1, 2]}}}}")
    lowered = lower_to_catalog_physical(apply_governance(compiled.sql, gov), ctx)
    trino = transpile(lowered, "trino", generated=True)
    assert ("IS NOT DISTINCT FROM" if op == "eq" else "IS DISTINCT FROM") in trino, trino
    with pytest.raises(Exception, match=rf"{name}\(\) has no form on db2"):
        transpile(lowered, "db2", generated=True)


def test_an_arrays_equality_takes_a_list(model):
    """A null is no list; a single value is the list of it (test_graphql_single_value_lists)."""
    from provisa.compiler.params import ParamCollector
    from provisa.compiler.sql_nodes import col
    from provisa.compiler.sql_where import _compile_column_filter

    with pytest.raises(ValueError, match="'eq' on an array column takes a list"):
        _compile_column_filter(col("scores", "t0"), {"eq": None}, ParamCollector(), "json", "INT[]")


# --- an array of an enum or a composite (REQ-2398) --------------------------------------------


@pytest.mark.parametrize("column", ["moods", "pairs"])
def test_an_array_of_a_non_primitive_offers_equality_of_a_json_list(model, column):
    native = get_named_type(_where_fields(model[0])[column].type)
    assert native.name == "NativeArrayFilter"
    for op in ("eq", "neq"):
        assert get_named_type(native.fields[op].type).name == "JSON"
    assert "is_null" in native.fields


def test_an_array_from_a_source_other_than_postgresql_offers_no_native_equality():
    from provisa.compiler.type_map import native_array_type

    assert native_array_type({"native_type": "bench_mood[]", "native_platform": "postgresql"}) == (
        "bench_mood[]"
    )
    assert (
        native_array_type({"native_type": "array(row(a integer))", "native_platform": "trino"})
        is None
    )
    assert native_array_type({"native_type": "bench_mood[]"}) is None
    typed = {
        "native_type": "integer[]",
        "native_platform": "postgresql",
        "array_depth": 1,
        "element_type": "integer",
    }
    assert native_array_type(typed) is None


@pytest.mark.parametrize(
    ("where", "predicate", "text"),
    [
        (
            '{moods: {eq: ["sad", "a,b", "quo\\"te", "{br}"]}}',
            'ARRAY_EQ("moods", CAST($1 AS bench_mood[]))',
            '{"sad","a,b","quo\\"te","{br}"}',
        ),
        (
            '{pairs: {neq: ["(1,x)", "(,\\"a,b\\")"]}}',
            'ARRAY_NE("pairs", CAST($1 AS bench_pair[]))',
            '{"(1,x)","(,\\"a,b\\")"}',
        ),
        ("{moods: {eq: []}}", 'ARRAY_EQ("moods", CAST($1 AS bench_mood[]))', "{}"),
    ],
)
def test_an_array_of_a_non_primitive_compiles_to_its_native_array_type(
    model, where, predicate, text
):
    compiled = _compiled(model, where)
    assert predicate in compiled.sql, compiled.sql
    assert list(compiled.params) == [text]


_NATIVE_ROWS = """
CREATE SCHEMA native_arrays;
SET search_path TO native_arrays;
CREATE TYPE bench_mood AS ENUM ('sad', 'a,b', 'quo"te', '{br}', 'NULL');
CREATE TYPE bench_pair AS (a integer, b text);
CREATE TABLE items (id integer, moods bench_mood[], pairs bench_pair[], hosts inet[]);
INSERT INTO items VALUES
  (1, ARRAY['sad', 'a,b', 'quo"te', '{br}', NULL]::bench_mood[],
      ARRAY[ROW(1, 'x')::bench_pair, ROW(NULL, 'a,b')::bench_pair, NULL],
      ARRAY['192.168.1.5/24'::inet, '::1'::inet, NULL]),
  (2, ARRAY['sad', 'NULL']::bench_mood[], ARRAY[ROW(1, 'x')::bench_pair], ARRAY['::1'::inet]),
  (3, '{}', '{}', '{}'),
  (4, NULL, NULL, NULL);
"""


@pytest.mark.parametrize(
    ("predicate", "value", "expected"),
    [
        # each element is its own, quoted: a comma, a quote, a brace, the word NULL; null is NULL
        ("array_eq(moods, CAST(%s AS bench_mood[]))", ["sad", "a,b", 'quo"te', "{br}", None], [1]),
        ("array_eq(moods, CAST(%s AS bench_mood[]))", ["sad", "NULL"], [2]),
        ("array_eq(moods, CAST(%s AS bench_mood[]))", [], [3]),
        ("array_ne(moods, CAST(%s AS bench_mood[]))", ["sad", "NULL"], [1, 3]),
        # a composite's text, its NULL field equal to a NULL field
        ("array_eq(pairs, CAST(%s AS bench_pair[]))", ["(1,x)", '(,"a,b")', None], [1]),
        ("array_eq(pairs, CAST(%s AS bench_pair[]))", ["(1,x)"], [2]),
    ],
)
def test_an_array_of_a_non_primitive_is_read_by_postgresqls_array_input(
    embedded_postgres, predicate, value, expected
):
    """REQ-2398: the list's text, PostgreSQL's array input of the elements in order, read as the
    column's own array type, compares element by element as the predicate compiles it."""
    import psycopg

    from provisa.compiler.sql_where import _native_array_text

    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS native_arrays CASCADE")
        conn.execute(_NATIVE_ROWS)
        got = conn.execute(
            f"SELECT id FROM items WHERE {predicate} ORDER BY id",
            (_native_array_text(value, "moods"),),
        ).fetchall()
        conn.execute("DROP SCHEMA native_arrays CASCADE")
    assert [row[0] for row in got] == expected


def test_an_array_of_a_subtype_is_compared_as_its_native_array(embedded_postgres):
    """REQ-2171: inet[] has no equality with text[]; the list cast to inet[] reads each element
    by inet's own input."""
    import psycopg

    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS native_arrays CASCADE")
        conn.execute(_NATIVE_ROWS)
        got = conn.execute(
            "SELECT id FROM items WHERE array_eq(hosts, CAST(ARRAY[%s, %s, %s] AS inet[]))",
            ("192.168.1.5/24", "::1", None),
        ).fetchall()
        conn.execute("DROP SCHEMA native_arrays CASCADE")
    assert got == [(1,)]


@pytest.mark.parametrize("value", ['"sad"', "[1]", "[{a: 1}]"])
def test_an_array_of_a_non_primitive_takes_a_list_of_texts(model, value):
    with pytest.raises(Exception, match="array column"):
        _compiled(model, f"{{moods: {{eq: {value}}}}}")


@pytest.mark.parametrize(("op", "name"), [("eq", "array_eq"), ("neq", "array_ne")])
@pytest.mark.parametrize("dialect", ["duckdb", "trino", "db2"])
def test_an_array_of_a_non_primitive_is_refused_by_name_off_postgresql(model, op, name, dialect):
    """REQ-2236: only PostgreSQL holds an array of its own enum or composite type; every other
    engine refuses its equality by name, through the polyfill grid."""
    _schema, ctx, gov, _tables = model
    compiled = _compiled(model, f'{{moods: {{{op}: ["sad"]}}}}')
    lowered = lower_to_catalog_physical(apply_governance(compiled.sql, gov), ctx)
    with pytest.raises(
        Exception, match=rf"{name}\(\) of an array of bench_mood has no form on {dialect}"
    ):
        transpile(lowered, dialect, generated=True)
    native = transpile(lowered, "postgres", generated=True)
    assert f"{name.upper()}(" in native.upper() and "BENCH_MOOD[]" in native.upper(), native


@pytest.mark.parametrize(
    ("where", "column", "compared"),
    [
        ('{moods: {eq: ["sad"]}}', "moods", 'ARRAY_EQ("moods$native", CAST($1 AS bench_mood[]))'),
        ('{tags: {contains: ["a"]}}', "tags", 'ARRAYCONTAINS("tags$native", CAST(ARRAY[$1]'),
    ],
)
def test_an_array_comparison_reads_the_array_not_its_json_form(model, where, column, compared):
    """REQ-2398: the governed relation reads a natively nested column as its JSON form (REQ-1965);
    an array comparison reads the array itself, under a name of its own beside it."""
    schema, ctx, gov, _tables = model
    (compiled,) = compile_query(
        parse_query(schema, f"{{ items(where: {where}) {{ id moods }} }}", ctx=ctx), ctx
    )
    lowered = lower_to_catalog_physical(apply_governance(compiled.sql, gov), ctx)
    native = transpile(lowered, "postgres", generated=True)
    assert compared in native, native
    assert f'"_provisa_source"."{column}" AS "{column}$native"' in native, native
    assert 'TO_JSONB("_provisa_source"."moods") AS "moods"' in native, native
