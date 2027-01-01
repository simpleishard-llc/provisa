# Copyright (c) 2026 Kenneth Stott
# Canary: 5f1e8b3a-9c24-4d7b-a6e0-3b8d2c7f4e19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The datasource cast (REQ-1965): a natively array, struct or map column handed over as JSON by
an expression the source or engine executes.

The compiler wraps each read of such a column in a marker call that carries the column's hidden
attributes (``native_json_marker``). ``resolve_native_json`` runs where the routed dialect is
known -- ``transpile`` -- and replaces each marker with that backend's own to-JSON expression,
from the one table below. Provisa executes nothing and touches no value.

Exactness inside the JSON, for an array of one primitive type (depth 1 or more): a decimal with a
declared precision is written as a string; a timestamp as the scalar column of its type writes
it (``json_response.dumps``): ISO 8601 with ``T``, no trailing zeros in its fraction,
``infinity`` and ``-infinity`` kept, a timestamp with time zone in UTC with its ``+00:00``, a BC
one ending with its era (``0044-03-15T10:20:30.5 BC``);
binary as a scalar binary value reads (``\\x00ff``,
``ir_types.bytea_hex``); a float that is not a number or is
infinite is refused by the backend, naming ``json.non_finite_number``. A struct, a map or an array
of them (depth 0) gets the backend's plain to-JSON: nothing inside it is typed. An array of JSON
values (``jsonb[]``) is the list of those values, never of their texts, by a form of its own.

A backend with no entry, or an element type its entry has no verified form for, is refused by
name: ``NativeJsonUnsupported`` (``query.json_operation_unsupported``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill
from provisa.transpiler.json_member import (
    _trino_stamp,
    marked_member,
    reads_its_array,
    resolve_members,
)

from provisa.core.json_refusal import NON_FINITE, JsonRefused
from provisa.core.native_types import json_array_depth, natively_nested

MARKER = "provisa_native_json"
#: A read of a natively nested column for an operation of PostgreSQL's arrays, or a comparison with
#: the value whole: the column itself, never its JSON form (provisa.transpiler.native_arrays).
ARRAY_MARKER = "provisa_native_array"
#: The same where the address read holds the column as JSON (a replica's).
HELD_AS_JSON = "provisa_json_array"
#: A value written into a natively nested column.
VALUE_MARKER = "provisa_native_value"


@dataclass(frozen=True)
class NestedColumn:
    """The hidden attributes of a natively nested column (``Column.array_depth``,
    ``element_type``, ``native_type``), as the translation reads them."""

    native_type: str
    array_depth: int = 0
    element_type: str | None = None
    #: The source type whose catalog spells ``native_type``; empty where the reader needs none.
    platform: str = ""


class NativeJsonUnsupported(JsonRefused):
    """A backend that has no verified way to hand this native value over as JSON."""

    code = "query.json_operation_unsupported"

    def __init__(
        self,
        backend: str,
        column: str,
        native_type: str,
        reason: str,
        *,
        operation: str = "to_json",
    ) -> None:
        self.params = {
            "operation": operation,
            "backend": backend,
            "column": column,
            "native_type": native_type,
        }
        super().__init__(
            f"{column}: {backend} has no verified way to "
            + (
                f"read a {native_type} column as JSON"
                if operation == "to_json"
                else f"read JSON as a {native_type} value"
            )
            + f" ({reason})"
        )


def native_json_marker(
    column: exp.Expr, nested: NestedColumn, marker: str = MARKER
) -> exp.Anonymous:
    """The marker the compiler emits for a read of a natively nested column."""
    return exp.Anonymous(
        this=marker,
        expressions=[
            column,
            exp.Literal.string(nested.native_type),
            exp.Literal.number(nested.array_depth),
            exp.Literal.string(nested.element_type or ""),
            exp.Literal.string(nested.platform),
        ],
    )


def marker_of(node: exp.Expr | None, *markers: str) -> tuple[str, exp.Expr, NestedColumn] | None:
    """Which of ``markers`` ``node`` is a call of, and the value and attributes it carries; None
    when it is none of them."""
    if not isinstance(node, exp.Anonymous):
        return None
    name = str(node.this).lower()
    if name not in markers:
        return None
    column, native, depth, element, platform = node.expressions
    return (
        name,
        column,
        NestedColumn(
            native_type=native.name,
            array_depth=int(depth.name),
            element_type=element.name or None,
            platform=platform.name,
        ),
    )


def marked_column(node: exp.Expr | None) -> tuple[exp.Expr, NestedColumn] | None:
    """The column and attributes a marker call carries; None when ``node`` is not a marker."""
    marked = marker_of(node, MARKER)
    return None if marked is None else marked[1:]


def _base(element_type: str) -> str:
    return element_type.split("(", 1)[0].strip()


def _has_time_zone(native_type: str) -> bool:
    # PostgreSQL's catalog spells a plain timestamp "timestamp without time zone".
    return "with time zone" in native_type or "timestamptz" in native_type


# An element's own expression: a template over ``{x}``, None for "as the backend writes it", or a
# function of the column's attributes giving either.
_ElementForm = str | None | Callable[[NestedColumn], "str | None"]


@dataclass(frozen=True)
class _Backend:
    """One backend's to-JSON forms. ``to_json`` is the template over ``{col}`` for the whole
    value; ``each`` maps every innermost element of a depth-``n`` array through a template over
    ``{x}``; ``elements`` gives, per element type, that template (None: no pre-cast needed).
    An element type missing from ``elements`` has no verified form on this backend.
    ``json_array`` gives, for a column and its depth, the list of an array of JSON values; None
    where this backend has no verified form of it."""

    to_json: str
    each: Callable[[str, int, str], str]
    elements: dict[str, _ElementForm]
    json_array: Callable[[str, int], str] | None = None


def _lambda_each(function: str, lambda_form: str) -> Callable[[str, int, str], str]:
    """Nested ``function(c, <lambda>)`` to depth ``n`` (DuckDB list_transform with
    ``LAMBDA x : ...``, Trino transform with ``x -> ...``)."""

    def each(col: str, depth: int, element: str) -> str:
        body = element.format(x=f"x{depth}")
        for level in range(depth, 0, -1):
            operand = col if level == 1 else f"x{level - 1}"
            body = f"{function}({operand}, {lambda_form.format(x=f'x{level}', body=body)})"
        return body

    return each


def _postgres_each(col: str, depth: int, element: str) -> str:
    """PostgreSQL has no element-wise map; an array's type records no dimensions and its depth is
    always 1 (``column_typing``), so the elements are unnested in order and re-collected. A NULL
    array stays NULL."""
    del depth
    mapped = element.format(x="x")
    # REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
    return (
        f"CASE WHEN {col} IS NULL THEN NULL ELSE "
        f"ARRAY(SELECT {mapped} FROM UNNEST({col}) WITH ORDINALITY AS u(x, i) ORDER BY i) END"
    )


def _postgres_json_array(col: str, depth: int) -> str:
    """An array of JSON values as the JSON list of them, a list of lists where it has dimensions."""
    del depth
    # REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
    return f"to_jsonb({col})"


def _duckdb_json_array(col: str, depth: int) -> str:
    """An array of JSON values as the JSON list of them, each value's own text: ``to_json`` writes
    a value past a double's digits as the double. The elements of an attached PostgreSQL's array
    are the values' texts (``VARCHAR[]``), which it writes as strings."""

    def listed(operand: str, level: int) -> str:
        x = f"x{level}"
        # REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
        value = f"CAST({x} AS VARCHAR)" if level == depth else listed(x, level + 1)
        # REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
        return (
            f"'[' || array_to_string(list_transform({operand}, "
            f"LAMBDA {x} : COALESCE({value}, 'null')), ',') || ']'"
        )

    # REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
    return f"CAST({listed(col, 1)} AS JSON)"


_AS_WRITTEN = None
_AS_VARCHAR = "CAST({x} AS VARCHAR)"
_AS_TEXT = "CAST({x} AS TEXT)"


def _sized_decimal(as_text: str) -> _ElementForm:
    """A decimal with a declared precision travels as a string, exact on every engine; one with
    none is floating point (REQ-1961) and is written as the backend writes a number."""
    return lambda nested: as_text if "(" in (nested.element_type or "") else None


def _timestamp(plain: str | None, with_time_zone: str) -> _ElementForm:
    """A timestamp element as the scalar column of its type writes it (REQ-1908, REQ-2171): one
    with a time zone at its instant in UTC, with ``+00:00`` (the native type, not the element type,
    says which); ``infinity`` and ``-infinity`` as themselves."""
    return lambda nested: with_time_zone if _has_time_zone(nested.native_type) else plain


def _duckdb_timestamp(held: str, offset: str) -> str:
    """A finite timestamp's ISO text, from DuckDB's own of ``held``, the element in UTC, which
    writes no trailing zero and marks a BC year after the date: the T, ``offset``, and the era last,
    as PostgreSQL's JSON has it. An infinite one is DuckDB's text of it, infinity or -infinity."""
    # REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
    text = f"replace(replace(CAST(CAST({held} AS TIMESTAMP) AS VARCHAR), ' (BC)', ''), ' ', 'T')"
    # REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
    return (
        f"CASE WHEN isfinite({{x}}) THEN {text} || '{offset}' "
        f"|| CASE WHEN year({held}) < 1 THEN ' BC' ELSE '' END "
        "ELSE CAST({x} AS VARCHAR) END"
    )


# PostgreSQL's own JSON of a timestamp is the scalar's text, era and infinities with it: the
# instant is taken to UTC and written so, its +00:00 before the era a BC one ends with.
# REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
_POSTGRES_TIMESTAMPTZ = (
    "CASE WHEN isfinite({x}) THEN regexp_replace("
    "btrim(CAST(to_jsonb({x} AT TIME ZONE 'UTC') AS TEXT), '\"'), '( BC)?$', '+00:00\\1') "
    "ELSE CAST({x} AS TEXT) END"
)


# A float element that is not a number or is infinite is not JSON. The backend refuses it, naming
# the rule; nothing is substituted for it.
# REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
_DUCKDB_FINITE = (
    f"CASE WHEN {{x}} IS NULL OR isfinite({{x}}) THEN {{x}} ELSE error('{NON_FINITE}') END"
)
# REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
_TRINO_FINITE = f"IF({{x}} IS NULL OR is_finite({{x}}), {{x}}, fail('{NON_FINITE}'))"
# PostgreSQL has no function that raises; a cast that cannot succeed raises with the rule's name
# in the source's own message ("invalid input syntax for type double precision"). The cast reads
# the element: a cast of a constant is evaluated when the statement is planned, branch taken or
# not, and refused every array of finite numbers.
# REQ-913: template a backend's to-JSON form authored from constants, its holes taking nodes
_POSTGRES_FINITE = (
    "CASE WHEN {x} IS NULL OR ({x} <> 'NaN' AND {x} <> 'Infinity' AND {x} <> '-Infinity') "
    f"THEN {{x}} ELSE CAST('{NON_FINITE}: ' || CAST({{x}} AS TEXT) AS DOUBLE PRECISION) END"
)


_BACKENDS: dict[str, _Backend] = {
    # Verified in-process: tests/unit/test_native_json_duckdb.py executes every form.
    "duckdb": _Backend(
        to_json="to_json({col})",
        each=_lambda_each("list_transform", "LAMBDA {x} : {body}"),
        elements={
            "text": _AS_WRITTEN,
            "smallint": _AS_WRITTEN,
            "integer": _AS_WRITTEN,
            "bigint": _AS_WRITTEN,
            "boolean": _AS_WRITTEN,
            "numeric": _sized_decimal(_AS_VARCHAR),
            "date": _AS_VARCHAR,
            "time": _AS_VARCHAR,
            "uuid": _AS_VARCHAR,
            "timestamp": _timestamp(
                _duckdb_timestamp("{x}", ""),
                _duckdb_timestamp("({x} AT TIME ZONE 'UTC')", "+00:00"),
            ),
            "bytea": "'\\x' || lower(hex({x}))",
            "float": _DUCKDB_FINITE,
            "double": _DUCKDB_FINITE,
        },
        json_array=_duckdb_json_array,
    ),
    # Pinned by the container lane: tests/integration/test_native_json_postgres_e2e.py.
    "postgres": _Backend(
        to_json="to_jsonb({col})",
        each=_postgres_each,
        elements={
            "text": _AS_WRITTEN,
            "smallint": _AS_WRITTEN,
            "integer": _AS_WRITTEN,
            "bigint": _AS_WRITTEN,
            "boolean": _AS_WRITTEN,
            "numeric": _sized_decimal(_AS_TEXT),
            "date": _AS_WRITTEN,
            "time": _AS_TEXT,
            # REQ-2167: interval_out's text, which database_to_xml writes of each element.
            # Pinned by tests/unit/test_native_json_postgres_finite.py on the embedded server.
            "interval": _AS_TEXT,
            "uuid": _AS_WRITTEN,
            "timestamp": _timestamp(_AS_WRITTEN, _POSTGRES_TIMESTAMPTZ),
            "bytea": "'\\x' || encode({x}, 'hex')",
            "float": _POSTGRES_FINITE,
            "double": _POSTGRES_FINITE,
        },
        # Pinned by tests/unit/test_json_value_arrays.py on the embedded server.
        json_array=_postgres_json_array,
    ),
    # Pinned by the container lane: tests/integration/test_native_json_trino_e2e.py.
    "trino": _Backend(
        to_json="CAST({col} AS JSON)",
        each=_lambda_each("transform", "{x} -> {body}"),
        elements={
            "text": _AS_WRITTEN,
            "smallint": _AS_WRITTEN,
            "integer": _AS_WRITTEN,
            "bigint": _AS_WRITTEN,
            "boolean": _AS_WRITTEN,
            "numeric": _sized_decimal(_AS_VARCHAR),
            "date": _AS_VARCHAR,
            "uuid": _AS_VARCHAR,
            # A timestamp(6) holds the microseconds whatever precision the element has, and no
            # infinity.
            "timestamp": _timestamp(
                _trino_stamp("CAST({x} AS TIMESTAMP(6))", ""),
                _trino_stamp("CAST({x} AT TIME ZONE 'UTC' AS TIMESTAMP(6))", "+00:00"),
            ),
            "bytea": "'\\x' || lower(to_hex({x}))",
            "float": _TRINO_FINITE,
            "double": _TRINO_FINITE,
        },
    ),
}
# REQ-2050: an instant's element is a timestamp element whose native type has a time zone -- the
# same form, which takes it to UTC before writing it.
for _backend in _BACKENDS.values():
    _backend.elements["timestamptz"] = _backend.elements["timestamp"]
_BACKENDS["postgresql"] = _BACKENDS["postgres"]


def to_json_sql(col: str, nested: NestedColumn, dialect: str, column_name: str) -> str:
    """The backend's own expression, in its dialect, that hands ``col`` over as JSON."""
    backend = _BACKENDS.get(dialect)
    if backend is None:
        raise NativeJsonUnsupported(dialect, column_name, nested.native_type, "no to-JSON form")
    json_depth = json_array_depth(nested.native_type)
    if json_depth:
        if backend.json_array is None:
            raise NativeJsonUnsupported(
                dialect, column_name, nested.native_type, "no verified form for an array of JSON"
            )
        return backend.json_array(col, json_depth)
    if nested.array_depth == 0 or nested.element_type is None:
        return backend.to_json.format(col=col)
    base = _base(nested.element_type)
    if base not in backend.elements:
        raise NativeJsonUnsupported(
            dialect,
            column_name,
            nested.native_type,
            f"no verified form for an element of type {nested.element_type}",
        )
    form = backend.elements[base]
    element = form(nested) if callable(form) else form
    if element is None:
        return backend.to_json.format(col=col)
    return backend.to_json.format(col=backend.each(col, nested.array_depth, element))


def _projected(node: exp.Expr) -> bool:
    """Whether the marker ``node`` is a result column of its select list or RETURNING, as
    ``mark_native_nested_reads`` emits one (aliased to the column's name)."""
    held = node.parent if isinstance(node.parent, exp.Alias) else node
    return held.arg_key == "expressions" and isinstance(held.parent, (exp.Select, exp.Returning))


def _read_natively(nested: NestedColumn, dialect: str) -> bool:
    """REQ-1965 (amended 2026-11-11, TYPED ARRAYS ARE AN IR TYPE): a typed array the engine holds
    in its own array type is read as that array, not its JSON form."""
    from provisa.core.ir_arrays import column_array_type, read_natively

    typed = column_array_type(nested.array_depth, nested.element_type)
    return typed is not None and read_natively(typed, dialect)


#: The subtypes held as their text whose array psycopg has no reader of (it ships no number for the
#: type), so the array comes back as PostgreSQL's one text of it, ``{"10:20:10,14,15",NULL}``. Its
#: source casts it to the text[] the model holds it as, each element the text its type writes. No
#: other array is cast: an inet's cast to text writes the /32 its own text leaves out, and a
#: char(n)'s drops its padding. A PostGIS array is read element by element (``_spatial_elements``).
_ARRAY_CAST_TO_TEXT = frozenset({"pg_snapshot"})


def _spatial_elements(col: str, nested: NestedColumn, dialect: str) -> str | None:
    """``col``, an array of a PostGIS type on a PostgreSQL source, as the text[] of its elements'
    WKT, each as the scalar column of its type is read and lands (REQ-1867, ``ir_types.POSTGIS``):
    the server's own text of an element is hex EWKB and its JSON of a geometry a GeoJSON object.
    None for any other column."""
    from provisa.core.ir_types import POSTGIS, element_subtype, landing_form

    if dialect not in ("postgres", "postgresql") or nested.array_depth == 0:
        return None
    subtype = element_subtype(nested.native_type, nested.platform or None)
    if subtype not in POSTGIS:
        return None
    element = landing_form(subtype, "postgres").format(col="{x}")
    return _postgres_each(col, nested.array_depth, element)


def _array_read(column: exp.Expr, nested: NestedColumn, dialect: str) -> exp.Expr:
    """``column``, a typed array read as the engine's own array value: a list of its elements."""
    from provisa.core.ir_types import element_subtype

    if dialect not in ("postgres", "postgresql"):
        return column
    spatial = _spatial_elements("__col", nested, dialect)
    if spatial is not None:
        # The elements' WKT, the column a hole the column's node takes.
        return fill(spatial, col=column, dialect="postgres")
    if element_subtype(nested.native_type, nested.platform or None) not in _ARRAY_CAST_TO_TEXT:
        return column
    return exp.Cast(this=column, to=exp.DataType.build("TEXT[]", dialect="postgres"))


def resolve_native_json(tree: exp.Expr, dialect: str, product: str | None = None) -> exp.Expr:
    """``tree`` (to be written in ``dialect``) with every marker replaced by that backend's to-JSON
    expression, in place -- except a result column that is a typed array the backend holds
    natively (``ir_arrays.read_natively``), which is read as that array (``_array_read``).
    ``product``: the one the statement is written for, where several share the dialect."""
    for node in list(tree.find_all(exp.Anonymous)):
        marked = marked_column(node)
        if marked is None:
            continue
        column, nested = marked
        if _projected(node) and _read_natively(nested, dialect):
            node.replace(_array_read(column, nested, dialect))
            continue
        if reads_its_array(node, dialect, product):
            node.replace(column)
            continue
        # The backend's form, its column a hole the column's node takes.
        written = _spatial_array_json("__col", nested, dialect)
        if written is None:
            written = to_json_sql("__col", nested, dialect, column.name)
        node.replace(fill(written, col=column, dialect=dialect))
    # A scalar column in a JSON object, from the table of its own (REQ-1867).
    resolve_members(tree, dialect, product)
    return tree


def strip_native_json(tree: exp.Expr, served_as_json: Callable[[exp.Expr], bool]) -> None:
    """Replace, in place, each marker whose column ``served_as_json`` accepts with the bare
    column: the address it is read from already holds JSON (a replica), so no cast applies. One
    read for an operation of the array is cast from that JSON (``HELD_AS_JSON``). A PostGIS
    column's JSON member is its bare column there too: the replica holds its WKT (REQ-1867)."""
    from provisa.core.ir_types import POSTGIS

    for node in list(tree.find_all(exp.Anonymous)):
        member = marked_member(node)
        if member is not None:
            if member[1] in POSTGIS and served_as_json(member[0]):
                node.replace(member[0])
            continue
        marked = marker_of(node, MARKER, ARRAY_MARKER)
        if marked is None or not served_as_json(marked[1]):
            continue
        name, column, _ = marked
        if name == MARKER:
            node.replace(column)
        else:
            node.set("this", HELD_AS_JSON)


def _spatial_array_json(col: str, nested: NestedColumn, dialect: str) -> str | None:
    """How a PostgreSQL source hands over ``col``, an array of a PostGIS type, as JSON -- landed,
    or inside a JSON object: the list of its elements' WKT (``_spatial_elements``). None for any
    other column."""
    elements = _spatial_elements(col, nested, dialect)
    if elements is None:
        return None
    return _BACKENDS["postgres"].to_json.format(col=elements)


def source_projection(columns: list, dialect: str) -> list[exp.Expr]:
    """The select list that reads a source table's rows for landing (REQ-1965), as nodes for
    ``dialect``: ``*`` for a table with no natively nested or subtyped column; otherwise every
    data column by name, each natively nested one through this backend's to-JSON expression under
    its own name -- so the store receives JSON, produced by the source or engine that holds the
    native value. ``columns`` are the registered columns (``name``, ``native_filter_type``, the
    three hidden attributes and the subtype).

    REQ-2171: a subtyped column is read in its subtype's own form (``ir_types.landing_form``), or
    as its text where the dialect has none: landing is total (REQ-2337)."""
    from provisa.core.ir_types import landing_form

    data = [c for c in columns if getattr(c, "native_filter_type", None) is None]
    if not any(getattr(c, "native_type", None) or getattr(c, "subtype", None) for c in data):
        return [exp.Star()]
    parts: list[exp.Expr] = []
    for c in data:
        column = exp.column(exp.to_identifier(c.name, quoted=True))
        native = getattr(c, "native_type", None)
        subtype = getattr(c, "subtype", None)
        if subtype:
            # The subtype's landing form, its column a hole the column's node takes.
            form = landing_form(subtype, dialect).format(col="__col")
            parts.append(_named(fill(form, col=column, dialect=dialect), c.name))
            continue
        if not natively_nested(native):
            parts.append(column)  # none recorded, or a character column's (REQ-1961)
            continue
        nested = NestedColumn(native, getattr(c, "array_depth", 0) or 0, c.element_type)
        # The backend's to-JSON form, its column a hole the column's node takes.
        written = _spatial_array_json("__col", nested, dialect)
        if written is None:
            written = to_json_sql("__col", nested, dialect, c.name)
        parts.append(_named(fill(written, col=column, dialect=dialect), c.name))
    return parts


def _named(value: exp.Expr, name: str) -> exp.Expr:
    return exp.alias_(value, exp.to_identifier(name, quoted=True))
