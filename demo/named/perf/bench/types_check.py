# Copyright (c) 2026 Kenneth Stott
# Canary: ee6e346b-d895-4b4d-8355-0de8bb2c6958
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The type fidelity comparison (REQ-2396): how Provisa, Hasura v2 and PostGraphile v5 return the
PostgreSQL types of the bench database, graded against PostgreSQL's own text of each value.

``pg_types`` holds the tables: a family of types each, a row per edge value. Each product exposes
those tables under its default naming; this module finds every product's names by GraphQL
introspection, asks for each column on its own (so one refused column hides no other), and grades
every tested value:

* exact: the returned value, as PostgreSQL would write it, is PostgreSQL's text of the value
  (true for ``t``, a JSON number's literal for its digits, a JSON array for the array's braces,
  a JSON object for jsonb's own spelling);
* changed: any other value; the report carries what came back, and says so when the only loss is
  an array's non-default lower bound, which a JSON list has no place for (REQ-2171, by design);
* refused: an error, or no field for the column; the report carries the error.

It then filters by each type: equality on the value, and the type's own operators of
``pg_types.OPERATOR_CASES``. A filter is graded exact when it returns the rows PostgreSQL's
predicate selects, wrong rows when it returns others, and not expressible when the product has no
such operator for the column (the report lists the operators it offers) or refuses the query.

Usage, against a running stack with the types tables created (``--setup``)::

    python types_check.py --provisa http://127.0.0.1:8001 --hasura http://127.0.0.1:28181 \\
        --postgraphile http://127.0.0.1:25678 --dsn postgresql://provisa:provisa@127.0.0.1:25632/provisa_bench
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import competitor_check as cc
import httpx
import pg_types as pt

SESSION_ZONE = "America/New_York"
EXACT, CHANGED, REFUSED = "exact", "changed", "refused"
WRONG_ROWS, NOT_EXPRESSIBLE = "wrong rows", "not expressible"
# The products compared: those that generate their API from the database. The hand-written
# resolver baseline (cc.BASELINES) has no models of the types tables, so it serves none of them.
# Constellation answers with Hasura's types and is not graded apart here.
PRODUCTS = ("provisa", "hasura", "postgraphile")
PRODUCT_LABEL = {
    "provisa": "Provisa",
    "hasura": "Hasura v2 Community Edition",
    "postgraphile": "PostGraphile v5",
}


@dataclass(frozen=True)
class Endpoints:
    """The base URL of each compared product (``PRODUCTS``)."""

    provisa: str
    hasura: str
    postgraphile: str

    def url(self, product: str) -> str:
        return getattr(self, product).rstrip("/") + cc.GRAPHQL_PATH[product]


# Where a product's filter of a table's rows is spelled, and the field of a column's comparison
# that is equality (PostGraphile's condition names the column's value itself).
FILTER_ARG = {"provisa": "where", "hasura": "where", "postgraphile": "condition"}
EQUALITY_OPERATOR: Mapping[str, str | None] = {
    "provisa": "eq",
    "hasura": "_eq",
    "postgraphile": None,
}
DETAIL_WIDTH = 100
# What a list that lost only its array's lower bounds carries beside the value: the loss is by
# design, an array keeps its list form on every JSON surface (REQ-2171).
NO_LOWER_BOUND = "(lower bound not carried, by design)"
# The dimensions PostgreSQL writes before an array with a non-default lower bound: [2:3]={5,6}.
_DIMENSIONS = re.compile(r"(?:\[-?\d+:-?\d+\])+=")


# --------------------------------------------------------------------------------------------
# Values as the wire carried them
# --------------------------------------------------------------------------------------------


class Lit(str):
    """A JSON number (or the constants NaN and Infinity) as the response wrote it, digit for digit:
    a double would lose what a numeric or a bigint carries."""


def parse_response(text: str) -> Any:
    return json.loads(text, parse_float=Lit, parse_int=Lit, parse_constant=Lit)


def _json_text(value: Any) -> str:
    """``value`` as jsonb writes a document: ``, `` and ``: `` separators, keys as given."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Lit | int | float):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_json_text(v) for v in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(
                f"{json.dumps(k, ensure_ascii=False)}: {_json_text(v)}" for k, v in value.items()
            )
            + "}"
        )
    raise TypeError(f"not a JSON value: {value!r}")


def _element_text(value: Any) -> str:
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, Lit):
        return str(value)
    if isinstance(value, str):
        return value
    return _json_text(value)


def _array_quoted(text: str, delimiter: str) -> bool:
    return (
        text == ""
        or text.upper() == "NULL"
        or any(ch in '"\\{}' + delimiter or ch.isspace() for ch in text)
    )


def pg_array_text(items: list[Any], delimiter: str = ",") -> str:
    """``items`` as PostgreSQL writes an array: braces, NULL, an element quoted when it holds the
    delimiter, a quote, a backslash, a brace or a space, or is empty or the word NULL."""
    parts = []
    for item in items:
        if item is None:
            parts.append("NULL")
        elif isinstance(item, list):
            parts.append(pg_array_text(item, delimiter))
        else:
            text = _element_text(item)
            if _array_quoted(text, delimiter):
                text = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
            parts.append(text)
    return "{" + delimiter.join(parts) + "}"


def returned_text(value: Any, pgtype: str) -> str | None:
    """A returned value as the text PostgreSQL would have given it: what exact is compared by."""
    if value is None:
        return None
    if pgtype in ("json", "jsonb"):
        return _json_text(value)  # a document of any shape: an array, a string, true
    if isinstance(value, list):
        return pg_array_text(value, ";" if pgtype == "_box" else ",")
    if isinstance(value, dict):
        return _json_text(value)
    return _element_text(value)


def shown(value: Any) -> str:
    """A returned value as the report spells it: JSON, so a string and a number differ."""
    text = _json_text(value)
    return text if len(text) <= DETAIL_WIDTH else text[: DETAIL_WIDTH - 1] + "…"


@dataclass(frozen=True)
class Grade:
    kind: str
    detail: str = ""


def grade_value(expected: str | None, got: Any, pgtype: str) -> Grade:
    text = returned_text(got, pgtype)
    if text == expected:
        return Grade(EXACT)
    if expected is not None and pgtype.startswith("_") and isinstance(got, list):
        dimensions = _DIMENSIONS.match(expected)
        if dimensions is not None and text == expected[dimensions.end() :]:
            return Grade(CHANGED, f"{shown(got)} {NO_LOWER_BOUND}")
    return Grade(CHANGED, shown(got))


# --------------------------------------------------------------------------------------------
# A product's schema, by introspection
# --------------------------------------------------------------------------------------------

_TYPE_REF = "kind name ofType { kind name ofType { kind name ofType { kind name ofType { kind name ofType { kind name } } } } }"
INTROSPECTION = (
    "query { __schema { queryType { name } types { kind name "
    f"fields {{ name args {{ name type {{ {_TYPE_REF} }} }} type {{ {_TYPE_REF} }} }} "
    f"inputFields {{ name type {{ {_TYPE_REF} }} }} enumValues {{ name }} }} }} }}"
)


def norm_name(name: str) -> str:
    """A name as products' inflections agree on it: lower case, letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def named(ref: Mapping[str, Any]) -> tuple[str, str]:
    """The named type under any list and non-null wrappers: its name and kind."""
    while ref.get("ofType") is not None:
        ref = ref["ofType"]
    return ref["name"], ref["kind"]


def type_text(ref: Mapping[str, Any]) -> str:
    """A type reference as a variable declaration spells it."""
    kind = ref["kind"]
    if kind == "NON_NULL":
        return type_text(ref["ofType"]) + "!"
    if kind == "LIST":
        return "[" + type_text(ref["ofType"]) + "]"
    return ref["name"]


@dataclass(frozen=True)
class Schema:
    query: str
    types: Mapping[str, Mapping[str, Any]]

    @classmethod
    def read(cls, introspection: Mapping[str, Any]) -> Schema:
        types = {t["name"]: t for t in introspection["__schema"]["types"]}
        return cls(introspection["__schema"]["queryType"]["name"], types)

    def fields(self, type_name: str) -> list[Mapping[str, Any]]:
        return self.types[type_name].get("fields") or []

    def input_fields(self, type_name: str) -> list[Mapping[str, Any]]:
        return self.types[type_name].get("inputFields") or []

    def enum_values(self, type_name: str) -> list[str]:
        """The names of an enum type's values; none for any other type."""
        return [v["name"] for v in self.types.get(type_name, {}).get("enumValues") or []]


class Unresolved(Exception):
    """A product has no field for a table or column."""


@dataclass(frozen=True)
class Names:
    """One table as a product names it."""

    root: str
    nodes: bool  # the rows are under ``nodes`` of the root field's object (a Relay connection)
    key: str
    columns: Mapping[str, str]  # PostgreSQL column -> the product's field
    filter_input: str | None  # the name of the input type of the root field's filter argument


def _root_candidates(product: str, table: str, fields: list[str]) -> list[str]:
    want = norm_name(table)
    if product == "provisa":
        found = [f for f in fields if norm_name(f).endswith(want) and "aggregate" not in f.lower()]
    elif product == "hasura":
        found = [f for f in fields if f == table]
    else:
        prefix = "all" + want
        found = [
            f
            for f in fields
            if norm_name(f).startswith(prefix) and len(norm_name(f)) - len(prefix) <= 4
        ]
    return sorted(found, key=lambda f: len(norm_name(f)))


def resolve(product: str, schema: Schema, fam: pt.Family) -> Names:
    roots = {f["name"]: f for f in schema.fields(schema.query)}
    found = _root_candidates(product, fam.table, list(roots))
    if not found:
        raise Unresolved(f"no query field for table {fam.table}")
    root = roots[found[0]]
    type_name, _ = named(root["type"])
    nodes = False
    row_type = type_name
    for f in schema.fields(type_name):
        if f["name"] == "nodes":
            nodes = True
            row_type, _ = named(f["type"])
    by_norm = {norm_name(f["name"]): f["name"] for f in schema.fields(row_type)}
    key = by_norm.get(norm_name(pt.KEY))
    if key is None:
        raise Unresolved(f"{found[0]} has no field for {pt.KEY}")
    columns = {
        c.name: by_norm[norm_name(c.name)] for c in fam.columns if norm_name(c.name) in by_norm
    }
    arg = next((a for a in root["args"] if a["name"] == FILTER_ARG[product]), None)
    filter_input = named(arg["type"])[0] if arg else None
    return Names(found[0], nodes, key, columns, filter_input)


def offered_operators(schema: Schema, names: Names, field_name: str) -> str:
    """The comparison operators a product's filter offers for a column, for the report."""
    if names.filter_input is None:
        return "no filter argument"
    comparison = next(
        (f for f in schema.input_fields(names.filter_input) if f["name"] == field_name), None
    )
    if comparison is None:
        return "no filter field for the column"
    type_name, kind = named(comparison["type"])
    if kind != "INPUT_OBJECT":
        return f"equality only ({type_name})"
    return ", ".join(f["name"] for f in schema.input_fields(type_name))


def filter_variable(
    schema: Schema, names: Names, field_name: str, operator: str | None
) -> tuple[str, str, str]:
    """The declared type, its scalar's name and kind of the value a filter on ``field_name`` takes
    (by ``operator``, or the column's own value where the product's condition takes it); raises
    Unresolved with what the product offers when it has no such filter."""
    if names.filter_input is None:
        raise Unresolved("no filter argument")
    comparison = next(
        (f for f in schema.input_fields(names.filter_input) if f["name"] == field_name), None
    )
    if comparison is None:
        raise Unresolved("no filter field for the column")
    ref = comparison["type"]
    if operator is not None:
        type_name, kind = named(ref)
        if kind != "INPUT_OBJECT":
            raise Unresolved(f"the column's filter takes a {type_name}, with no operators")
        op = next((f for f in schema.input_fields(type_name) if f["name"] == operator), None)
        if op is None:
            raise Unresolved(
                f"no operator {operator}; offers: {offered_operators(schema, names, field_name)}"
            )
        ref = op["type"]
    scalar, kind = named(ref)
    return type_text(ref), scalar, kind


# --------------------------------------------------------------------------------------------
# Asking
# --------------------------------------------------------------------------------------------


def error_text(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= 300 else text[:299] + "…"


def ask(
    client: httpx.Client,
    endpoints: Endpoints,
    product: str,
    query: str,
    variables: Mapping[str, Any] | None = None,
) -> Any:
    """One GraphQL request; the answer's ``data``, its numbers as written. Errors raise."""
    headers = {"X-Provisa-Role": cc.PROVISA_ROLE} if product == "provisa" else {}
    resp = client.post(
        endpoints.url(product),
        json={"query": query, "variables": dict(variables or {})},
        headers=headers,
    )
    try:
        body = parse_response(resp.text)
    except ValueError as exc:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}") from exc
    if body.get("errors"):
        raise RuntimeError(json.dumps(body["errors"], ensure_ascii=False))
    if resp.status_code != 200 or body.get("data") is None:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    return body["data"]


def introspect(client: httpx.Client, endpoints: Endpoints, product: str) -> Schema:
    return Schema.read(ask(client, endpoints, product, INTROSPECTION))


def select_text(
    names: Names, selection: list[str], arguments: str = "", declarations: str = ""
) -> str:
    inner = " ".join(selection)
    body = (
        f"{names.root}{arguments} {{ nodes {{ {inner} }} }}"
        if names.nodes
        else f"{names.root}{arguments} {{ {inner} }}"
    )
    return f"query{declarations} {{ {body} }}"


def rows_of(names: Names, data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    answer = data[names.root]
    return answer["nodes"] if names.nodes else answer


def fetch_column(
    client: httpx.Client, endpoints: Endpoints, product: str, names: Names, field_name: str
) -> dict[str, Any]:
    """Every row's value of one column, by row key."""
    data = ask(client, endpoints, product, select_text(names, [names.key, field_name]))
    return {str(row[names.key]): row[field_name] for row in rows_of(names, data)}


# --------------------------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ValueResult:
    table: str
    column: str
    pgtype: str
    label: str
    expected: str | None
    grade: str
    detail: str


@dataclass(frozen=True)
class FilterResult:
    kind: str  # "equality" or "operator"
    id: str
    table: str
    column: str
    description: str
    grade: str
    detail: str


@dataclass
class ProductResult:
    product: str
    values: list[ValueResult] = field(default_factory=list)
    filters: list[FilterResult] = field(default_factory=list)


def _check_values(
    client: httpx.Client,
    endpoints: Endpoints,
    product: str,
    fam: pt.Family,
    names: Names | Unresolved,
    expected: Mapping[tuple[int, str], str | None],
) -> list[ValueResult]:
    out: list[ValueResult] = []
    for column in fam.columns:
        cases = [c for c in fam.cases if c.column == column.name]
        failure: str | None = None
        returned: dict[str, Any] = {}
        if isinstance(names, Unresolved):
            failure = str(names)
        elif column.name not in names.columns:
            failure = f"no field for column {column.name}"
        else:
            try:
                returned = fetch_column(
                    client, endpoints, product, names, names.columns[column.name]
                )
            except (RuntimeError, httpx.HTTPError, KeyError, TypeError) as exc:
                failure = error_text(exc)
        for case in cases:
            row = fam.key_of(case)
            want = expected[(row, column.name)]
            if failure is not None:
                grade = Grade(REFUSED, failure)
            elif str(row) not in returned:
                grade = Grade(REFUSED, f"row {row} not returned")
            else:
                grade = grade_value(want, returned[str(row)], column.pgtype)
            out.append(
                ValueResult(
                    fam.table,
                    column.name,
                    column.pgtype,
                    case.label,
                    want,
                    grade.kind,
                    grade.detail,
                )
            )
    return out


def enum_value(text: str, scalar: str, values: list[str]) -> str:
    """The value of enum ``scalar`` that names the label ``text``: the label itself, or the label
    as a GraphQL name spells it (upper case, each character a name cannot hold an underscore)."""
    if text in values:
        return text
    spelled = re.sub(r"[^A-Za-z0-9_]", "_", text).upper()
    if spelled[:1].isdigit():
        spelled = f"V_{spelled}"
    if spelled not in values:
        raise ValueError(f"no value of the enum {scalar} names {text!r}")
    return spelled


def json_scalar(scalar: str, kind: str) -> bool:
    """Whether a filter variable of ``scalar`` takes a JSON value."""
    return kind == "SCALAR" and scalar.lower() in ("json", "jsonb", "jsonscalar")


def filter_value(
    text: str,
    scalar: str,
    kind: str,
    enum_values: list[str] | None = None,
    number: Callable[[], str] | None = None,
) -> Any:
    """The text PostgreSQL gave a value as the value of a filter whose variable is ``scalar``: an
    enum's value naming it (``enum_values``, the enum's), and for a number filter a value whose
    text is no number (a money's ``$1,234.56``) as the number PostgreSQL reads it as (``number``)."""
    if kind == "ENUM":
        return enum_value(text, scalar, enum_values or [])
    if kind != "SCALAR":
        raise ValueError(f"the filter takes a {kind.lower().replace('_', ' ')} ({scalar})")
    lowered = scalar.lower()
    if lowered in ("int", "float"):
        convert = int if lowered == "int" else float
        try:
            got = convert(text)
        except ValueError:
            if number is None:
                raise
            got = convert(number())
        if not math.isfinite(got):  # JSON, and so a GraphQL Float, holds no NaN or infinity
            raise ValueError(f"a {scalar} holds no {text}")
        return got
    if lowered == "boolean":
        return text == "t"
    if json_scalar(scalar, kind):
        return json.loads(text)
    return text


def number_reader(
    cursor: Any, table: str, column: pt.Column, text: str
) -> Callable[[], str] | None:
    """How a number filter reads ``column``'s value ``text`` when the text is no number (a money's
    ``$1,234.56``): PostgreSQL's numeric reading of it. None for an array (pgtype ``_...``): its
    text is no number and the array type has no cast to numeric, so its filter takes the text."""
    if column.pgtype.startswith("_"):
        return None
    return lambda: pt.number_text(cursor, table, column.name, text)


def listed(declared: str) -> bool:
    """Whether a variable declared ``declared`` (``[Int]``, ``[String]!``) takes a list."""
    return declared.startswith("[")


def equality_value(
    cursor: Any,
    table: str,
    column: pt.Column,
    text: str,
    declared: str,
    scalar: str,
    kind: str,
    schema: Schema,
) -> Any:
    """The value an equality filter on ``column`` takes for the value whose PostgreSQL text is
    ``text``. A filter declared as a list (REQ-2398's array _eq) takes the array's elements in
    order, each as the value of the list's scalar, a NULL element null. A JSON filter of an array
    (pgtype ``_...``: REQ-2398's eq of an array of an enum or a composite) takes the JSON list of
    its elements' texts in order, a NULL element null. Any other takes the text as the value of
    its scalar (``filter_value``)."""
    if json_scalar(scalar, kind) and column.pgtype.startswith("_"):
        return pt.element_texts(cursor, table, column.name, text)
    if listed(declared):
        return [
            None
            if element is None
            else filter_value(element, scalar, kind, schema.enum_values(scalar))
            for element in pt.element_texts(cursor, table, column.name, text)
        ]
    return filter_value(
        text,
        scalar,
        kind,
        schema.enum_values(scalar),
        number_reader(cursor, table, column, text),
    )


def _run_filter(
    client: httpx.Client,
    endpoints: Endpoints,
    product: str,
    schema: Schema,
    names: Names,
    column: str,
    operator: str | None,
    value: Callable[[str, str, str], Any],
    expected_ids: frozenset[int],
) -> Grade:
    field_name = names.columns.get(column)
    if field_name is None:
        return Grade(NOT_EXPRESSIBLE, f"no field for column {column}")
    try:
        declared, scalar, kind = filter_variable(schema, names, field_name, operator)
        variable = value(declared, scalar, kind)
    except Unresolved as exc:
        return Grade(NOT_EXPRESSIBLE, str(exc))
    except ValueError as exc:
        return Grade(NOT_EXPRESSIBLE, error_text(exc))
    condition = f"{{{operator}: $v}}" if operator is not None else "$v"
    arguments = f"({FILTER_ARG[product]}: {{{field_name}: {condition}}})"
    query = select_text(names, [names.key], arguments, f"($v: {declared})")
    try:
        data = ask(client, endpoints, product, query, {"v": variable})
    except (RuntimeError, httpx.HTTPError, KeyError, TypeError) as exc:
        return Grade(NOT_EXPRESSIBLE, error_text(exc))
    got = frozenset(int(row[names.key]) for row in rows_of(names, data))
    if got == expected_ids:
        return Grade(EXACT)
    return Grade(WRONG_ROWS, f"returned rows {sorted(got)}, expected {sorted(expected_ids)}")


def _check_filters(
    client: httpx.Client,
    endpoints: Endpoints,
    product: str,
    schema: Schema,
    resolved: Mapping[str, Names | Unresolved],
    cursor: Any,
    expected: Mapping[str, Mapping[tuple[int, str], str | None]],
) -> list[FilterResult]:
    out: list[FilterResult] = []
    for fam in pt.FAMILIES:
        names = resolved[fam.table]
        if fam.table == pt.ARRAY_EACH:
            continue  # array equality is graded on ty_array; this table grades values only
        for column in fam.columns:
            first = next(
                (c for c in fam.cases if c.column == column.name and c.sql != "NULL"), None
            )
            if first is None:
                continue
            text = expected[fam.table][(fam.key_of(first), column.name)]
            assert text is not None
            ids = pt.expected_ids_text(cursor, fam.table, column.name, text)
            description = f"{column.name} = {text if len(text) <= 40 else text[:39] + '…'}"
            if isinstance(names, Unresolved):
                grade = Grade(NOT_EXPRESSIBLE, str(names))
            else:
                grade = _run_filter(
                    client,
                    endpoints,
                    product,
                    schema,
                    names,
                    column.name,
                    EQUALITY_OPERATOR[product],
                    lambda declared, scalar, kind, text=text, column=column, table=fam.table: (
                        equality_value(cursor, table, column, text, declared, scalar, kind, schema)
                    ),
                    ids,
                )
            out.append(
                FilterResult(
                    "equality",
                    f"eq:{fam.table}.{column.name}",
                    fam.table,
                    column.name,
                    description,
                    grade.kind,
                    grade.detail,
                )
            )
    for case in pt.OPERATOR_CASES:
        names = resolved[case.table]
        ids = pt.expected_ids(cursor, case.table, case.predicate)
        spelled = case.operators.get(product)
        if isinstance(names, Unresolved):
            grade = Grade(NOT_EXPRESSIBLE, str(names))
        elif spelled is None:
            field_name = names.columns.get(case.column)
            offers = (
                offered_operators(schema, names, field_name)
                if field_name
                else "no field for the column"
            )
            grade = Grade(NOT_EXPRESSIBLE, f"no such operator; the filter offers: {offers}")
        else:
            operator, value = spelled
            grade = _run_filter(
                client,
                endpoints,
                product,
                schema,
                names,
                case.column,
                operator,
                lambda _d, _s, _k, v=value: v,
                ids,
            )
        out.append(
            FilterResult(
                "operator",
                case.id,
                case.table,
                case.column,
                case.description,
                grade.kind,
                grade.detail,
            )
        )
    return out


def check(endpoints: Endpoints, cursor: Any, timeout: float = 120.0) -> dict[str, ProductResult]:
    """Every value and filter on every product, graded."""
    expected = {fam.table: pt.expected_text(cursor, fam) for fam in pt.FAMILIES}
    results: dict[str, ProductResult] = {}
    with httpx.Client(timeout=timeout) as client:
        for product in PRODUCTS:
            result = ProductResult(product)
            schema = introspect(client, endpoints, product)
            resolved: dict[str, Names | Unresolved] = {}
            for fam in pt.FAMILIES:
                try:
                    resolved[fam.table] = resolve(product, schema, fam)
                except Unresolved as exc:
                    resolved[fam.table] = exc
            for fam in pt.FAMILIES:
                result.values += _check_values(
                    client, endpoints, product, fam, resolved[fam.table], expected[fam.table]
                )
            result.filters = _check_filters(
                client, endpoints, product, schema, resolved, cursor, expected
            )
            results[product] = result
    return results


# --------------------------------------------------------------------------------------------
# The report: a markdown table per product
# --------------------------------------------------------------------------------------------


def _cell(text: str | None) -> str:
    if text is None:
        return "NULL"
    flat = text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "⏎").replace("\t", "⇥")
    return flat if len(flat) <= DETAIL_WIDTH else flat[: DETAIL_WIDTH - 1] + "…"


def _counts(rows: list[Any], kinds: tuple[str, ...]) -> list[int]:
    return [sum(1 for r in rows if r.grade == k) for k in kinds]


def render_product(result: ProductResult, zone: str, version: str) -> str:
    lines = [
        f"## {PRODUCT_LABEL[result.product]}",
        "",
        f"PostgreSQL {version}, session time zone {zone}. Graded against PostgreSQL's text of each value.",
        "",
        "### Values by family",
        "",
        "| table | exact | changed | refused | total |",
        "|---|---:|---:|---:|---:|",
    ]
    for fam in pt.FAMILIES:
        rows = [r for r in result.values if r.table == fam.table]
        e, c, r = _counts(rows, (EXACT, CHANGED, REFUSED))
        lines.append(f"| {fam.table} | {e} | {c} | {r} | {len(rows)} |")
    e, c, r = _counts(result.values, (EXACT, CHANGED, REFUSED))
    lines += [f"| **all** | **{e}** | **{c}** | **{r}** | **{len(result.values)}** |", ""]
    lines += [
        "### Every value",
        "",
        "| table | column | type | case | PostgreSQL text | grade | returned or error |",
        "|---|---|---|---|---|---|---|",
    ]
    for v in result.values:
        lines.append(
            f"| {v.table} | {v.column} | {v.pgtype} | {v.label} | {_cell(v.expected)} | {v.grade} | {_cell(v.detail)} |"
        )
    lines += ["", "### Filters", ""]
    for kind, title in (
        ("equality", "Equality on each type"),
        ("operator", "Each type's own operators"),
    ):
        rows = [f for f in result.filters if f.kind == kind]
        e, w, n = _counts(rows, (EXACT, WRONG_ROWS, NOT_EXPRESSIBLE))
        lines += [
            f"#### {title}: {e} exact, {w} wrong rows, {n} not expressible",
            "",
            "| case | filter | grade | detail |",
            "|---|---|---|---|",
        ]
        for f in rows:
            lines.append(f"| {f.id} | {_cell(f.description)} | {f.grade} | {_cell(f.detail)} |")
        lines.append("")
    return "\n".join(lines)


def render(results: Mapping[str, ProductResult], zone: str, version: str) -> str:
    return "\n".join(
        ["# Type fidelity: PostgreSQL types through each GraphQL front door", ""]
        + [render_product(results[p], zone, version) for p in PRODUCTS]
    )


# --------------------------------------------------------------------------------------------
# The products' setup
# --------------------------------------------------------------------------------------------


def prepare_database(cursor: Any) -> None:
    """Create the types tables and set the bench database's session time zone to a non-UTC zone.
    Products read the zone when they connect: run this before they start."""
    pt.create_all(cursor)
    cursor.execute("SELECT current_database()")
    database = cursor.fetchone()[0]
    cursor.execute(f'ALTER DATABASE "{database}" SET timezone TO %s', (SESSION_ZONE,))


def hasura_tables() -> list[dict[str, Any]]:
    return [{"table": {"schema": "public", "name": f.table}} for f in pt.FAMILIES]


def apply_hasura_metadata(base_url: str, timeout: float = 120.0) -> None:
    """Replace Hasura's metadata with the competitor comparison's source and the types tables
    tracked (no other table), and refuse an inconsistent result."""
    metadata = json.loads(cc.HASURA_METADATA.read_text())
    metadata["sources"][0]["tables"] = hasura_tables()
    base = base_url.rstrip("/")
    with httpx.Client(timeout=timeout) as client:
        client.post(
            f"{base}/v1/metadata",
            json={"type": "replace_metadata", "version": 2, "args": {"metadata": metadata}},
        ).raise_for_status()
        resp = client.post(
            f"{base}/v1/metadata", json={"type": "get_inconsistent_metadata", "args": {}}
        )
        resp.raise_for_status()
        body = resp.json()
        if not body.get("is_consistent"):
            raise RuntimeError(f"Hasura metadata is inconsistent: {json.dumps(body)[:600]}")


def provisa_config(perf_config: Mapping[str, Any]) -> dict[str, Any]:
    """The perf demo's config cut to its one PostgreSQL source with the types tables (not the
    orders tables): every column of each, its data_type the catalogue's PostgreSQL type (REQ-1426: a column is
    registered with its type)."""
    sources = [s for s in perf_config["sources"] if s["id"] == cc.PROVISA_SOURCE]
    orders = [t for t in perf_config["tables"] if t["source_id"] == cc.PROVISA_SOURCE]
    if len(sources) != 1 or not orders:
        raise ValueError(f"the perf config has no {cc.PROVISA_SOURCE} source with tables")
    visible = orders[0]["columns"][0]["visible_to"]
    domain = orders[0]["domain_id"]
    tables = [
        {
            "source_id": cc.PROVISA_SOURCE,
            "domain_id": domain,
            "schema": "public",
            "table": fam.table,
            "description": fam.description,
            "columns": [
                {
                    "name": pt.KEY,
                    "data_type": pt.KEY_TYPE,
                    "is_primary_key": True,
                    "visible_to": visible,
                },
                *({"name": c.name, "data_type": c.ddl, "visible_to": visible} for c in fam.columns),
            ],
        }
        for fam in pt.FAMILIES
    ]
    kept = {k: perf_config[k] for k in cc.PROVISA_KEPT_SECTIONS if k in perf_config}
    return {**kept, "sources": sources, "tables": tables, "relationships": []}


def main(argv: list[str] | None = None) -> int:
    import psycopg2

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provisa", required=True)
    parser.add_argument("--hasura", required=True)
    parser.add_argument("--postgraphile", required=True)
    parser.add_argument(
        "--dsn", required=True, help="the bench PostgreSQL database, to read PostgreSQL's own text"
    )
    parser.add_argument("--setup", action="store_true", help="create the types tables first")
    parser.add_argument("--out", help="write the markdown report here")
    args = parser.parse_args(argv)
    if args.setup:
        setup = psycopg2.connect(args.dsn)
        setup.autocommit = True
        prepare_database(setup.cursor())
        setup.close()
    # a connection opened after the zone was set reads PostgreSQL's text in that zone
    conn = psycopg2.connect(args.dsn)
    conn.autocommit = True
    cursor = conn.cursor()
    results = check(Endpoints(args.provisa, args.hasura, args.postgraphile), cursor)
    cursor.execute("SHOW timezone")
    zone = cursor.fetchone()[0]
    cursor.execute("SHOW server_version")
    version = cursor.fetchone()[0]
    report = render(results, zone, version)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(report)
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
