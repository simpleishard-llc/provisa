# Copyright (c) 2026 Kenneth Stott
# Canary: 28e97ab6-6aef-4a3f-87a5-596fc0db3343
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The type fidelity comparison's pieces that need no stack (REQ-2396): how a returned value is
read back as PostgreSQL's text and graded, how a product's names are found by introspection, how
a filter is spelled and graded, the report, and the products' setup. The products themselves are
asked end to end in tests/integration/test_bench_types_e2e.py."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import pg_types as pt  # noqa: E402
import types_check as tc  # noqa: E402

PERF_CONFIG = yaml.safe_load((cc.PERF / "config.yaml").read_text())


def wire(text: str) -> Any:
    return tc.parse_response(text)


# ---- values ---------------------------------------------------------------------------------


def test_a_number_keeps_the_digits_the_response_wrote() -> None:
    body = wire('{"v": 12345678901234567890.12345678901234567890, "i": 9007199254740993, "n": NaN}')
    assert tc.returned_text(body["v"], "numeric") == "12345678901234567890.12345678901234567890"
    assert tc.returned_text(body["i"], "int8") == "9007199254740993"
    assert tc.returned_text(body["n"], "float8") == "NaN"


@pytest.mark.parametrize(
    ("expected", "returned", "pgtype", "kind"),
    [
        ("t", True, "bool", tc.EXACT),
        ("f", False, "bool", tc.EXACT),
        (None, None, "int4", tc.EXACT),
        ("5", "5", "int4", tc.EXACT),
        ("NaN", "NaN", "float8", tc.EXACT),
        ("2020-01-02 03:04:05.123456-05", "2020-01-02 03:04:05.123456-05", "timestamptz", tc.EXACT),
        (
            "2020-01-02 03:04:05.123456-05",
            "2020-01-02T08:04:05.123456+00:00",
            "timestamptz",
            tc.CHANGED,
        ),
        ("infinity", None, "timestamptz", tc.CHANGED),
        (None, "x", "text", tc.CHANGED),
        ("null", None, "jsonb", tc.CHANGED),
        ("0.10", wire("0.1"), "numeric", tc.CHANGED),
        ("0.10", wire("0.10"), "numeric", tc.EXACT),
    ],
)
def test_a_scalar_is_graded_by_its_text(
    expected: Any, returned: Any, pgtype: str, kind: str
) -> None:
    assert tc.grade_value(expected, returned, pgtype).kind == kind


def test_a_changed_value_carries_what_came_back() -> None:
    grade = tc.grade_value("2020-01-02 03:04:05-05", "2020-01-02T08:04:05Z", "timestamptz")
    assert grade == tc.Grade(tc.CHANGED, '"2020-01-02T08:04:05Z"')
    assert tc.grade_value("5", wire("5.0"), "int4").detail == "5.0"


def test_jsonb_is_exact_only_in_its_own_spelling_and_key_order() -> None:
    assert tc.grade_value('{"a": 2, "bb": 1}', wire('{"a": 2, "bb": 1}'), "jsonb").kind == tc.EXACT
    assert (
        tc.grade_value('{"a": 2, "bb": 1}', wire('{"bb": 1, "a": 2}'), "jsonb").kind == tc.CHANGED
    )
    assert (
        tc.grade_value(
            '{"a": null, "b": {"c": null}}', wire('{"a":null,"b":{"c":null}}'), "jsonb"
        ).kind
        == tc.EXACT
    )
    assert (
        tc.grade_value(
            "12345678901234567890.12345678901234567890",
            wire("12345678901234567890.1234567890123456789"),
            "jsonb",
        ).kind
        == tc.CHANGED
    )


def test_an_array_is_written_as_postgresql_writes_it() -> None:
    elements = [
        "a,b",
        'with "quotes"',
        "{braces}",
        "back\\slash",
        " lead ",
        "",
        "NULL",
        None,
        "plain",
    ]
    assert tc.returned_text(elements, "_text") == (
        '{"a,b","with \\"quotes\\"","{braces}","back\\\\slash"," lead ","","NULL",NULL,plain}'
    )
    assert tc.returned_text([], "_int4") == "{}"
    assert tc.returned_text([wire("1"), None, wire("3")], "_int4") == "{1,NULL,3}"
    assert (
        tc.returned_text([[wire("1"), wire("2")], [wire("3"), wire("4")]], "_int4")
        == "{{1,2},{3,4}}"
    )
    assert tc.returned_text([True, None], "_bool") == "{t,NULL}"
    assert tc.returned_text([{"a": 1}, None], "_jsonb") == '{"{\\"a\\": 1}",NULL}'
    assert tc.returned_text(["(1,1),(0,0)", None], "_box") == "{(1,1),(0,0);NULL}"


@pytest.mark.parametrize(
    ("returned", "pgtype", "text"),
    [
        ([], "jsonb", "[]"),
        (["x", "y"], "jsonb", '["x", "y"]'),
        (True, "jsonb", "true"),
        ("string", "json", '"string"'),
        ({"a": [1, None]}, "jsonb", '{"a": [1, null]}'),
    ],
)
def test_a_json_value_is_written_as_its_json_text(returned: Any, pgtype: str, text: str) -> None:
    assert tc.returned_text(returned, pgtype) == text


def test_an_array_with_a_lower_bound_comes_back_changed() -> None:
    assert tc.grade_value("[2:3]={5,6}", [wire("5"), wire("6")], "_int4").kind == tc.CHANGED
    assert tc.grade_value("{5,6}", [wire("5"), wire("6")], "_int4").kind == tc.EXACT


@pytest.mark.parametrize(
    ("expected", "returned", "pgtype"),
    [
        ("[2:3]={5,6}", "[5, 6]", "_int4"),
        ("[0:1][0:1]={{1,2},{3,4}}", "[[1, 2], [3, 4]]", "_int4"),
        ("[-1:0]={x,y}", '["x", "y"]', "_text"),
    ],
)
def test_a_list_that_lost_only_the_lower_bound_says_so(
    expected: str, returned: str, pgtype: str
) -> None:
    """REQ-2171: an array keeps its list form and a non-default lower bound is not carried. The
    grade says that is all that changed."""
    grade = tc.grade_value(expected, wire(returned), pgtype)
    assert grade == tc.Grade(tc.CHANGED, f"{returned} {tc.NO_LOWER_BOUND}")


@pytest.mark.parametrize(
    ("expected", "returned", "pgtype"),
    [
        ("[2:3]={5,6}", "[5, 7]", "_int4"),  # an element changed too
        ("[2:3]={5,6}", "null", "_int4"),
        ("{5,6}", "[5, 7]", "_int4"),  # no lower bound to lose
        ("[2:3]={5,6}", '"{5,6}"', "_int4"),  # a text could have carried it
        ("[1:2]={5,6}", "[5, 6]", "text"),  # no array: its text only looks like one
    ],
)
def test_any_other_change_is_not_laid_to_the_lower_bound(
    expected: str, returned: str, pgtype: str
) -> None:
    assert tc.grade_value(expected, wire(returned), pgtype) == tc.Grade(tc.CHANGED, returned)


# ---- names, by introspection ----------------------------------------------------------------


def ref(name: str, kind: str = "SCALAR", *wrappers: str) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": kind, "name": name, "ofType": None}
    for wrapper in wrappers:
        out = {"kind": wrapper, "name": None, "ofType": out}
    return out


def schema_of(
    root: str,
    row_type: str,
    fields: list[str],
    *,
    nodes: bool,
    filter_arg: str,
    filter_type: str,
    filter_fields: dict[str, dict[str, Any]],
    extra_roots: tuple[str, ...] = (),
) -> tc.Schema:
    row = {
        "kind": "OBJECT",
        "name": row_type,
        "fields": [{"name": n, "args": [], "type": ref("String")} for n in fields],
    }
    types: list[dict[str, Any]] = [row]
    root_type_name = row_type
    if nodes:
        root_type_name = row_type + "Connection"
        types.append(
            {
                "kind": "OBJECT",
                "name": root_type_name,
                "fields": [
                    {
                        "name": "nodes",
                        "args": [],
                        "type": ref(row_type, "OBJECT", "NON_NULL", "LIST", "NON_NULL"),
                    }
                ],
            }
        )
    args = [{"name": filter_arg, "type": ref(filter_type, "INPUT_OBJECT")}]
    queries = [
        {
            "name": n,
            "args": args,
            "type": ref(root_type_name, "OBJECT", "NON_NULL", "LIST", "NON_NULL"),
        }
        for n in (root, *extra_roots)
    ]
    types.append({"kind": "OBJECT", "name": "Query", "fields": queries})
    types.append(
        {
            "kind": "INPUT_OBJECT",
            "name": filter_type,
            "inputFields": [{"name": n, "type": t} for n, t in filter_fields.items()],
        }
    )
    return tc.Schema.read({"__schema": {"queryType": {"name": "Query"}, "types": types}})


JSON_FAMILY = pt.family("ty_json")


def test_a_products_names_are_found_by_introspection() -> None:
    provisa = schema_of(
        "pb__ty_json",
        "pb__ty_json_row",
        ["caseNo", "cJson", "cJsonb", "cJsonpath"],
        nodes=False,
        filter_arg="where",
        filter_type="pb__ty_json_bool_exp",
        filter_fields={},
        extra_roots=("pb__ty_jsonAggregate",),
    )
    names = tc.resolve("provisa", provisa, JSON_FAMILY)
    assert (names.root, names.nodes, names.key) == ("pb__ty_json", False, "caseNo")
    assert names.columns == {"c_json": "cJson", "c_jsonb": "cJsonb", "c_jsonpath": "cJsonpath"}

    hasura = schema_of(
        "ty_json",
        "ty_json",
        ["case_no", "c_json", "c_jsonb"],
        nodes=False,
        filter_arg="where",
        filter_type="ty_json_bool_exp",
        filter_fields={},
        extra_roots=("ty_json_aggregate", "ty_json_by_pk"),
    )
    names = tc.resolve("hasura", hasura, JSON_FAMILY)
    assert (names.root, names.key) == ("ty_json", "case_no")
    assert set(names.columns) == {"c_json", "c_jsonb"}  # a column with no field is left out

    graphile = schema_of(
        "allTyJsons",
        "TyJson",
        ["caseNo", "cJson", "cJsonb", "cJsonpath"],
        nodes=True,
        filter_arg="condition",
        filter_type="TyJsonCondition",
        filter_fields={},
    )
    names = tc.resolve("postgraphile", graphile, JSON_FAMILY)
    assert (names.root, names.nodes, names.key) == ("allTyJsons", True, "caseNo")


def test_postgraphile_names_the_column_with_digits_by_its_own_inflection() -> None:
    graphile = schema_of(
        "allTyNumbers",
        "TyNumber",
        ["caseNo", "cFloat4", "cFloat8", "cNumeric", "cNumeric205", "cMoney"],
        nodes=True,
        filter_arg="condition",
        filter_type="TyNumberCondition",
        filter_fields={},
    )
    names = tc.resolve("postgraphile", graphile, pt.family("ty_number"))
    assert names.columns["c_numeric_20_5"] == "cNumeric205"


def test_a_table_the_product_does_not_name_is_unresolved() -> None:
    hasura = schema_of(
        "ty_jsonx",
        "r",
        ["case_no"],
        nodes=False,
        filter_arg="where",
        filter_type="b",
        filter_fields={},
    )
    with pytest.raises(tc.Unresolved, match="no query field for table ty_json"):
        tc.resolve("hasura", hasura, JSON_FAMILY)


def test_the_longer_table_name_does_not_stand_in_for_the_shorter() -> None:
    graphile = schema_of(
        "allTyTextsearches",
        "TyTextsearch",
        ["caseNo"],
        nodes=True,
        filter_arg="condition",
        filter_type="C",
        filter_fields={},
        extra_roots=("allTyTexts",),
    )
    assert tc.resolve("postgraphile", graphile, pt.family("ty_text")).root == "allTyTexts"
    assert (
        tc.resolve("postgraphile", graphile, pt.family("ty_textsearch")).root == "allTyTextsearches"
    )


# ---- filters --------------------------------------------------------------------------------

HASURA_FILTER = {
    "c_jsonb": {
        "type": ref("jsonb_comparison_exp", "INPUT_OBJECT"),
    },
    "c_int": {"type": ref("Int_comparison_exp", "INPUT_OBJECT")},
}


def hasura_schema() -> tc.Schema:
    s = schema_of(
        "ty_json",
        "ty_json",
        ["case_no", "c_jsonb"],
        nodes=False,
        filter_arg="where",
        filter_type="ty_json_bool_exp",
        filter_fields={"c_jsonb": ref("jsonb_comparison_exp", "INPUT_OBJECT")},
    )
    types = dict(s.types)
    types["jsonb_comparison_exp"] = {
        "kind": "INPUT_OBJECT",
        "name": "jsonb_comparison_exp",
        "inputFields": [
            {"name": "_contains", "type": ref("jsonb")},
            {"name": "_eq", "type": ref("jsonb")},
            {"name": "_has_key", "type": ref("String")},
            {"name": "_has_keys_any", "type": ref("String", "SCALAR", "NON_NULL", "LIST")},
        ],
    }
    return tc.Schema(s.query, types)


def test_the_operators_a_product_offers_are_read_from_its_filter_input() -> None:
    schema = hasura_schema()
    names = tc.resolve("hasura", schema, JSON_FAMILY)
    assert (
        tc.offered_operators(schema, names, "c_jsonb") == "_contains, _eq, _has_key, _has_keys_any"
    )
    assert tc.offered_operators(schema, names, "c_json") == "no filter field for the column"


def test_a_filter_variable_is_declared_with_the_operators_own_type() -> None:
    schema = hasura_schema()
    names = tc.resolve("hasura", schema, JSON_FAMILY)
    assert tc.filter_variable(schema, names, "c_jsonb", "_contains") == ("jsonb", "jsonb", "SCALAR")
    assert tc.filter_variable(schema, names, "c_jsonb", "_has_keys_any") == (
        "[String!]",
        "String",
        "SCALAR",
    )
    with pytest.raises(tc.Unresolved, match="no operator _overlaps; offers: _contains, _eq"):
        tc.filter_variable(schema, names, "c_jsonb", "_overlaps")


@pytest.mark.parametrize(
    ("text", "scalar", "kind", "value"),
    [
        ("42", "Int", "SCALAR", 42),
        ("1.5", "Float", "SCALAR", 1.5),
        ("t", "Boolean", "SCALAR", True),
        ("f", "Boolean", "SCALAR", False),
        ("2020-01-02", "Date", "SCALAR", "2020-01-02"),
        ('{"a": 1}', "jsonb", "SCALAR", {"a": 1}),
    ],
)
def test_the_text_of_a_value_becomes_the_value_of_the_filters_scalar(
    text: str, scalar: str, kind: str, value: Any
) -> None:
    assert tc.filter_value(text, scalar, kind) == value


def test_a_value_the_filter_cannot_take_is_refused() -> None:
    with pytest.raises(ValueError, match="list"):
        tc.filter_value("{1,2}", "Int", "LIST")
    with pytest.raises(ValueError):
        tc.filter_value("NaN", "Int", "SCALAR")
    # JSON holds no NaN or infinity, so neither does a Float variable
    for special in ("NaN", "Infinity", "-Infinity"):
        with pytest.raises(ValueError, match=f"a Float holds no {special}"):
            tc.filter_value(special, "Float", "SCALAR")


def test_an_enum_filter_takes_the_value_naming_the_label() -> None:
    values = ["SAD", "A_B", "QUO_TE", "WITH_SPACE", "_BR_"]
    assert tc.filter_value("sad", "bench_mood_Enum", "ENUM", values) == "SAD"
    assert tc.filter_value("a,b", "bench_mood_Enum", "ENUM", values) == "A_B"
    assert tc.filter_value("{br}", "bench_mood_Enum", "ENUM", values) == "_BR_"
    assert tc.filter_value("sad", "mood", "ENUM", ["sad", "SAD"]) == "sad"
    with pytest.raises(ValueError, match="no value of the enum bench_mood_Enum names 'glad'"):
        tc.filter_value("glad", "bench_mood_Enum", "ENUM", values)


def test_a_number_filter_takes_a_money_as_the_number_postgresql_reads_it_as() -> None:
    assert tc.filter_value("$1,234.56", "Float", "SCALAR", number=lambda: "1234.56") == 1234.56
    assert tc.filter_value("$7.00", "Int", "SCALAR", number=lambda: "7") == 7
    with pytest.raises(ValueError):
        tc.filter_value("$1,234.56", "Float", "SCALAR")


def test_only_a_scalar_column_is_read_as_a_number() -> None:
    """An array's text ({} or {1,NULL}) is no number and has no cast to numeric: its equality filter
    takes the text as it is, never PostgreSQL's numeric reading of it."""

    class Cursor:
        def __init__(self) -> None:
            self.statements: list[tuple[str, Any]] = []

        def execute(self, sql: str, params: Any = None) -> None:
            self.statements.append((sql, params))

        def fetchone(self) -> tuple[str]:
            return ("1234.56",)

    cursor = Cursor()
    array = pt.family("ty_array").column("c_int4_arr")
    assert tc.number_reader(cursor, "ty_array", array, "{}") is None
    with pytest.raises(ValueError, match="invalid literal for int"):
        tc.filter_value(
            "{}", "Int", "SCALAR", number=tc.number_reader(cursor, "ty_array", array, "{}")
        )
    assert cursor.statements == []
    money = pt.family("ty_number").column("c_money")
    read = tc.number_reader(cursor, "ty_number", money, "$1,234.56")
    assert read is not None
    assert tc.filter_value("$1,234.56", "Float", "SCALAR", number=read) == 1234.56
    assert "c_money::numeric" in cursor.statements[0][0]


class _ElementCursor:
    """A cursor answering element_texts' one query with ``row``."""

    def __init__(self, row: tuple[Any, Any] | None) -> None:
        self.row = row
        self.statements: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.statements.append((sql, params))

    def fetchone(self) -> tuple[Any, Any] | None:
        return self.row


def test_a_list_declared_equality_takes_the_arrays_elements_in_order() -> None:
    """REQ-2398's array _eq takes a list: each element as the value of the list's scalar, a NULL
    element null, in the array's order; a scalar-declared one takes the array's text."""
    schema = tc.Schema("Query", {})
    array = pt.family("ty_array").column("c_int8_arr")
    cursor = _ElementCursor((1, ["9007199254740993", None, "-1"]))
    got = tc.equality_value(
        cursor, "ty_array", array, "{9007199254740993,NULL,-1}", "[Int]", "Int", "SCALAR", schema
    )
    assert got == [9007199254740993, None, -1]
    sql, params = cursor.statements[0]
    assert "generate_subscripts(c_int8_arr, 1)" in sql and "ORDER BY n" in sql
    assert params == ("{9007199254740993,NULL,-1}",)
    texts = _ElementCursor((1, ["a,b", None]))
    assert tc.equality_value(
        texts, "ty_array", array, '{"a,b",NULL}', "[String]!", "String", "SCALAR", schema
    ) == ["a,b", None]
    hasura = _ElementCursor(None)
    assert (
        tc.equality_value(hasura, "ty_array", array, "{1,2}", "_int8", "_int8", "SCALAR", schema)
        == "{1,2}"
    )
    assert hasura.statements == []


def test_a_json_equality_of_an_array_takes_the_list_of_its_elements_texts() -> None:
    """REQ-2398's eq of an array of an enum or a composite takes a JSON list: each element's
    PostgreSQL text in the array's order, a NULL element null. A JSON column's takes its document."""
    schema = tc.Schema("Query", {})
    pairs = pt.family("ty_array").column("c_pair_arr")
    cursor = _ElementCursor((1, ["(1,x)", '(,"a,b")', None]))
    got = tc.equality_value(
        cursor, "ty_array", pairs, '{"(1,x)","(,\\"a,b\\")",NULL}', "JSON", "JSON", "SCALAR", schema
    )
    assert got == ["(1,x)", '(,"a,b")', None]
    assert "generate_subscripts(c_pair_arr, 1)" in cursor.statements[0][0]
    document = pt.family("ty_json").column("c_jsonb")
    plain = _ElementCursor(None)
    assert tc.equality_value(
        plain, "ty_json", document, '{"a": 1}', "JSON", "JSON", "SCALAR", schema
    ) == {"a": 1}
    assert plain.statements == []


def test_element_texts_is_a_statement_the_driver_can_bind() -> None:
    """psycopg2 reads every % of a statement with parameters as a placeholder: format's own is
    written %%, so the one parameter is the array's text (run 48808622552: IndexError)."""
    cursor = _ElementCursor((1, ["1"]))
    pt.element_texts(cursor, "ty_array", "c_int4_arr", "{1}")
    sql, params = cursor.statements[0]
    assert sql.replace("%%", "").count("%s") == len(params) == 1


def test_an_empty_array_is_the_empty_list_and_more_dimensions_are_refused() -> None:
    assert pt.element_texts(_ElementCursor((None, None)), "ty_array", "c_text_arr", "{}") == []
    with pytest.raises(ValueError, match="2 dimensions"):
        pt.element_texts(_ElementCursor((2, ["1", "2"])), "ty_array", "c_int4_arr", "{{1},{2}}")
    with pytest.raises(ValueError, match="no row of ty_array"):
        pt.element_texts(_ElementCursor(None), "ty_array", "c_int4_arr", "{9}")


def test_an_enum_types_values_are_read_by_introspection() -> None:
    schema = tc.Schema(
        "Query",
        {
            "bench_mood_Enum": {
                "kind": "ENUM",
                "name": "bench_mood_Enum",
                "enumValues": [{"name": "SAD"}, {"name": "A_B"}],
            }
        },
    )
    assert schema.enum_values("bench_mood_Enum") == ["SAD", "A_B"]
    assert schema.enum_values("String") == []
    assert "enumValues { name }" in tc.INTROSPECTION


def graphql_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


ENDPOINTS = tc.Endpoints("http://p", "http://h", "http://g")


def answer(data: Any) -> httpx.Response:
    return httpx.Response(200, text=json.dumps({"data": data}))


def test_a_filter_returning_the_predicates_rows_is_exact_and_other_rows_are_wrong() -> None:
    schema = hasura_schema()
    names = tc.resolve("hasura", schema, JSON_FAMILY)
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return answer({"ty_json": [{"case_no": 4}, {"case_no": 9}]})

    with graphql_client(handler) as client:
        exact = tc._run_filter(
            client,
            ENDPOINTS,
            "hasura",
            schema,
            names,
            "c_jsonb",
            "_contains",
            lambda d, s, k: {"a": 1},
            frozenset({4, 9}),
        )
        wrong = tc._run_filter(
            client,
            ENDPOINTS,
            "hasura",
            schema,
            names,
            "c_jsonb",
            "_contains",
            lambda d, s, k: {"a": 1},
            frozenset({4}),
        )
    assert exact == tc.Grade(tc.EXACT)
    assert wrong == tc.Grade(tc.WRONG_ROWS, "returned rows [4, 9], expected [4]")
    assert (
        seen[0]["query"]
        == "query($v: jsonb) { ty_json(where: {c_jsonb: {_contains: $v}}) { case_no } }"
    )
    assert seen[0]["variables"] == {"v": {"a": 1}}


def test_a_filter_the_product_refuses_or_lacks_is_not_expressible() -> None:
    schema = hasura_schema()
    names = tc.resolve("hasura", schema, JSON_FAMILY)

    def refuses(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=json.dumps({"errors": [{"message": "no such function"}]}))

    with graphql_client(refuses) as client:
        refused = tc._run_filter(
            client,
            ENDPOINTS,
            "hasura",
            schema,
            names,
            "c_jsonb",
            "_contains",
            lambda d, s, k: 1,
            frozenset({1}),
        )
        lacking = tc._run_filter(
            client,
            ENDPOINTS,
            "hasura",
            schema,
            names,
            "c_jsonb",
            "_overlaps",
            lambda d, s, k: 1,
            frozenset({1}),
        )
    assert refused.kind == tc.NOT_EXPRESSIBLE
    assert "no such function" in refused.detail
    assert lacking.kind == tc.NOT_EXPRESSIBLE
    assert lacking.detail.startswith("no operator _overlaps; offers: _contains")


def test_a_column_the_product_returns_is_graded_value_by_value_and_a_refused_one_is_refused() -> (
    None
):
    schema = hasura_schema()
    names = tc.resolve("hasura", schema, JSON_FAMILY)
    fam = JSON_FAMILY
    expected = {(fam.key_of(c), c.column): "x" for c in fam.cases}
    key_order = next(c for c in fam.cases if c.column == "c_jsonb" and c.label == "key_order")
    expected[(fam.key_of(key_order), "c_jsonb")] = '{"a": 2, "bb": 1, "ccc": 3}'

    def handler(request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["query"]
        if "c_jsonb" in query:
            rows = [
                {"case_no": fam.key_of(c), "c_jsonb": None}
                for c in fam.cases
                if c.column == "c_jsonb"
            ]
            for row in rows:
                if row["case_no"] == fam.key_of(key_order):
                    row["c_jsonb"] = {"bb": 1, "a": 2, "ccc": 3}  # type: ignore[assignment]
            return httpx.Response(200, text=json.dumps({"data": {"ty_json": rows}}))
        return httpx.Response(200, text=json.dumps({"errors": [{"message": "field not found"}]}))

    with graphql_client(handler) as client:
        results = tc._check_values(client, ENDPOINTS, "hasura", fam, names, expected)
    by = {(r.column, r.label): r for r in results}
    assert by[("c_jsonb", "key_order")].grade == tc.CHANGED
    assert by[("c_jsonb", "key_order")].detail == '{"bb": 1, "a": 2, "ccc": 3}'
    assert by[("c_jsonb", "duplicate_keys")].grade == tc.CHANGED  # null came back for "x"
    assert by[("c_json", "key_order")].grade == tc.REFUSED  # no field for it in this schema
    assert by[("c_json", "key_order")].detail == "no field for column c_json"
    assert len(results) == len(fam.cases)


@pytest.mark.parametrize(
    ("column", "label", "expected", "returned", "grade"),
    [
        ("c_money", "amount", "$1,234.56", '"$1,234.56"', tc.Grade(tc.EXACT)),
        ("c_money", "amount", "$1,234.56", "1234.56", tc.Grade(tc.CHANGED, "1234.56")),
        ("c_money", "amount", "$1,234.56", '"1234.56"', tc.Grade(tc.CHANGED, '"1234.56"')),
        ("c_float4", "above_2_24", "1.6777216e+07", "1.6777216e+07", tc.Grade(tc.EXACT)),
        ("c_float4", "above_2_24", "1.6777216e+07", "16777216", tc.Grade(tc.CHANGED, "16777216")),
        (
            "c_float8",
            "above_2_53",
            "9.007199254740992e+15",
            "9.007199254740992e+15",
            tc.Grade(tc.EXACT),
        ),
        (
            "c_float8",
            "above_2_53",
            "9.007199254740992e+15",
            "9007199254740992",
            tc.Grade(tc.CHANGED, "9007199254740992"),
        ),
    ],
)
def test_the_same_answer_is_graded_the_same_on_every_product(
    column: str, label: str, expected: str, returned: str, grade: tc.Grade
) -> None:
    """One rule, whichever product answers: the text of the value against PostgreSQL's."""
    fam = pt.family("ty_number")
    case = next(c for c in fam.cases if (c.column, c.label) == (column, label))
    key = fam.key_of(case)
    texts = {(fam.key_of(c), c.column): None for c in fam.cases} | {(key, column): expected}
    graded = {}
    for product in tc.PRODUCTS:
        nodes = product == "postgraphile"  # its rows are a connection's
        names = tc.Names("rows", nodes, pt.KEY, {column: "v"}, None)
        rows = f'[{{"{pt.KEY}": {key}, "v": {returned}}}]'
        body = f'{{"data": {{"rows": {f'{{"nodes": {rows}}}' if nodes else rows}}}}}'
        with graphql_client(lambda _request, body=body: httpx.Response(200, text=body)) as client:
            values = tc._check_values(client, ENDPOINTS, product, fam, names, texts)
        got = next(v for v in values if (v.column, v.label) == (column, label))
        graded[product] = tc.Grade(got.grade, got.detail)
    assert graded == dict.fromkeys(tc.PRODUCTS, grade)


def test_an_unresolved_table_refuses_every_value_with_the_reason() -> None:
    fam = JSON_FAMILY
    expected = {(fam.key_of(c), c.column): None for c in fam.cases}
    with graphql_client(lambda r: answer({})) as client:
        results = tc._check_values(
            client,
            ENDPOINTS,
            "hasura",
            fam,
            tc.Unresolved("no query field for table ty_json"),
            expected,
        )
    assert {r.grade for r in results} == {tc.REFUSED}
    assert {r.detail for r in results} == {"no query field for table ty_json"}


# ---- report and setup -----------------------------------------------------------------------


def test_the_report_has_a_table_per_product_and_counts_each_grade() -> None:
    values = [
        tc.ValueResult("ty_integer", "c_int4", "int4", "max", "2147483647", tc.EXACT, ""),
        tc.ValueResult(
            "ty_integer",
            "c_int8",
            "int8",
            "min",
            "-9223372036854775808",
            tc.CHANGED,
            "-9223372036854776000",
        ),
        tc.ValueResult("ty_json", "c_jsonb", "jsonb", "a|b", "{}", tc.REFUSED, "no\nfield"),
    ]
    filters = [
        tc.FilterResult(
            "equality", "eq:ty_integer.c_int4", "ty_integer", "c_int4", "c_int4 = 1", tc.EXACT, ""
        ),
        tc.FilterResult(
            "operator",
            "jsonb_contains",
            "ty_json",
            "c_jsonb",
            "contains",
            tc.NOT_EXPRESSIBLE,
            "no such operator",
        ),
    ]
    results = {p: tc.ProductResult(p, list(values), list(filters)) for p in tc.PRODUCTS}
    report = tc.render(results, "America/New_York", "16.3")
    for label in tc.PRODUCT_LABEL.values():
        assert f"## {label}" in report
    assert report.count("| **all** | **1** | **1** | **1** | **3** |") == 3
    assert (
        "| ty_integer | c_int8 | int8 | min | -9223372036854775808 | changed | -9223372036854776000 |"
        in report
    )
    assert "no⏎field" in report
    assert "#### Equality on each type: 1 exact, 0 wrong rows, 0 not expressible" in report
    assert "#### Each type's own operators: 0 exact, 0 wrong rows, 1 not expressible" in report
    assert "session time zone America/New_York" in report


def test_the_provisa_config_serves_every_types_table_from_the_one_source() -> None:
    config = tc.provisa_config(PERF_CONFIG)
    assert [s["id"] for s in config["sources"]] == ["bench-postgresql"]
    assert [t["table"] for t in config["tables"]] == [f.table for f in pt.FAMILIES]
    assert config["relationships"] == []
    visible = next(t for t in PERF_CONFIG["tables"] if t["table"] == "orders")["columns"][0][
        "visible_to"
    ]
    for table, fam in zip(config["tables"], pt.FAMILIES, strict=True):
        assert [c["name"] for c in table["columns"]] == [pt.KEY, *(c.name for c in fam.columns)]
        assert [c["data_type"] for c in table["columns"]] == [
            pt.KEY_TYPE,
            *(c.ddl for c in fam.columns),
        ]  # generated from the catalogue, arrays included
        assert all(c["visible_to"] == visible for c in table["columns"])
        assert table["columns"][0]["is_primary_key"] is True


def test_hasura_tracks_every_types_table() -> None:
    assert [t["table"]["name"] for t in tc.hasura_tables()] == [f.table for f in pt.FAMILIES]


def test_the_database_is_prepared_with_a_session_zone_that_is_not_utc() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[tuple[str, Any]] = []

        def execute(self, sql: str, params: Any = None) -> None:
            self.statements.append((sql, params))

        def fetchone(self) -> tuple[str]:
            return ("provisa_bench",)

    cursor = Cursor()
    tc.prepare_database(cursor)
    assert cursor.statements[-1] == (
        'ALTER DATABASE "provisa_bench" SET timezone TO %s',
        ("America/New_York",),
    )
    assert any(s.startswith("CREATE TABLE ty_array_each") for s, _ in cursor.statements)
    assert tc.SESSION_ZONE.upper() not in ("UTC", "ETC/UTC")


def test_element_texts_reads_a_composite_element_whole(embedded_postgres) -> None:
    """unnest in FROM spreads a composite element over its fields: each element is read by its
    subscript, so (1,x) stays one element (run 48813658486: malformed record literal "1")."""
    import psycopg

    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS element_texts CASCADE")
        conn.execute(
            "CREATE SCHEMA element_texts; SET search_path TO element_texts;"
            "CREATE TYPE pair AS (a int, b text);"
            "CREATE TABLE t (id int, c pair[]);"
            """INSERT INTO t VALUES (1, '{"(1,x)","(,\\"a,b\\")",NULL}')"""
        )
        try:
            got = pt.element_texts(conn.cursor(), "t", "c", '{"(1,x)","(,\\"a,b\\")",NULL}')
        finally:
            conn.execute("DROP SCHEMA element_texts CASCADE")
    assert got == ["(1,x)", '(,"a,b")', None]


def test_a_composite_of_null_fields_is_graded_by_its_output_text(embedded_postgres) -> None:
    """ROW(NULL, NULL) IS NULL is true, yet the value is no NULL: its output function writes (,),
    the text a client gets. A NULL composite stays NULL, and so does a NULL element."""
    import psycopg

    fam = pt.family("ty_composite")
    case = {c.label: fam.key_of(c) for c in fam.cases if c.column == "c_pair"}
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS composite_nulls CASCADE")
        conn.execute("CREATE SCHEMA composite_nulls")
        conn.execute("SET search_path TO composite_nulls")
        try:
            cursor = conn.cursor()
            for statement in pt.create_statements(fam):
                cursor.execute(statement)  # type: ignore[arg-type]
            expected = pt.expected_text(cursor, fam)
            ids = pt.expected_ids_text(cursor, fam.table, "c_pair", "(,)")
            empty = pt.expected_ids_text(cursor, fam.table, "c_pair", "")
            cursor.execute("CREATE TABLE arrays (case_no int, c bench_pair[])")
            cursor.execute(
                "INSERT INTO arrays VALUES (1, ARRAY[ROW(NULL, NULL)::bench_pair, NULL])"
            )
            elements = pt.element_texts(cursor, "arrays", "c", '{"(,)",NULL}')
        finally:
            conn.execute("DROP SCHEMA composite_nulls CASCADE")
    assert expected[(case["all_null_fields"], "c_pair")] == "(,)"
    assert expected[(case[pt.NULL_LABEL], "c_pair")] is None
    assert ids == {case["all_null_fields"]}
    assert empty == frozenset()
    assert elements == ["(,)", None]


def test_the_null_test_takes_a_type_with_no_equality(embedded_postgres) -> None:
    """json and point have no = operator: the NULL test of a value needs none."""
    import psycopg

    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        for value in ("'{}'::json", "'(1,2)'::point"):
            row = conn.execute(
                f"SELECT {pt.output_text('v')} IS NOT NULL FROM (SELECT {value} AS v) t"  # type: ignore[arg-type]
            ).fetchone()
            assert row == (True,), value
