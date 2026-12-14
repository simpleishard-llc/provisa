# Copyright (c) 2026 Kenneth Stott
# Canary: 497dc85c-db96-44c2-ad8f-48c5ae2ac44b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""the engine type → GraphQL scalar mapping (REQ-010).

Nullability preserved from INFORMATION_SCHEMA. Custom scalars for DateTime, Date, Time, Interval,
JSON, BigInt, and one per subtype a native GraphQL type does not fit (REQ-2171).
"""

# Requirements: REQ-010, REQ-306

import functools
from collections.abc import Mapping
from typing import cast

from provisa.compiler.naming import to_pascal_case
from provisa.core.ir_arrays import ArrayType, column_array_type
from provisa.core.ir_types import SUBTYPES, CalendarText, element_subtype, infinity_of

from graphql import (
    GraphQLBoolean as _GraphQLBoolean,
    GraphQLFloat as _GraphQLFloat,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLInt as _GraphQLInt,
    GraphQLList,
    GraphQLNonNull,
    GraphQLScalarType,
    GraphQLString as _GraphQLString,
)

# graphql-core 3.2.x: __new__ returns GraphQLNamedType instead of Self;
# re-bind scalars with explicit GraphQLScalarType annotation so Pyright narrows correctly.
GraphQLString: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLString)
GraphQLInt: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLInt)
GraphQLFloat: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLFloat)
GraphQLBoolean: GraphQLScalarType = cast(GraphQLScalarType, _GraphQLBoolean)

# --- Custom scalars ---


def _iso_temporal(kind: str, value: object) -> str:  # object-ok: an engine's date/time value
    """Date and time values are ALWAYS ISO 8601 strings in a GraphQL response — never a number. A
    driver's date/datetime renders with ``isoformat()`` (``2026-01-02T03:04:05``, not ``str()``'s
    space-separated form); engine text is already ISO. A number (an epoch offset in unknown units)
    or anything else is a wrong type for this column and raises (a GraphQL field error).
    PostgreSQL's infinite date or timestamp is its own text, ``infinity`` or ``-infinity``
    (ir_types.infinite_date), never the edge date the IR holds it at. A BC date or one past year
    9999 (ir_types.CalendarText) is as PostgreSQL's JSON writes it (``0044-03-15 BC``,
    ``10000-01-01``; REQ-1908, amended 2026-12-12)."""
    from datetime import date

    if sign := infinity_of(value):
        return "infinity" if sign > 0 else "-infinity"
    if isinstance(value, date):  # datetime is a date subclass
        return value.isoformat()
    if isinstance(value, CalendarText):
        return value.iso_text
    if isinstance(value, str):
        return value
    raise TypeError(f"{kind} cannot represent {type(value).__name__} value {value!r}")


DateTime: GraphQLScalarType = cast(
    GraphQLScalarType,
    GraphQLScalarType(
        "DateTime",
        description="ISO 8601 datetime string",
        serialize=lambda v: _iso_temporal("DateTime", v),
        parse_value=str,
    ),
)

Date: GraphQLScalarType = cast(
    GraphQLScalarType,
    GraphQLScalarType(
        "Date",
        description="ISO 8601 date string",
        serialize=lambda v: _iso_temporal("Date", v),
        parse_value=str,
    ),
)


def _serialize_time(value: object) -> str:  # object-ok: an engine's time value, typed below
    """A time of day in PostgreSQL's text form (REQ-2171): engine text already is; a driver's
    ``time`` drops its fraction's trailing zeros and an offset's zero minutes, and keeps the
    offset. Anything else is a wrong type for this column and raises (a GraphQL field error)."""
    from datetime import time

    if isinstance(value, str):
        return value
    if not isinstance(value, time):
        raise TypeError(f"Time cannot represent {type(value).__name__} value {value!r}")
    clock = value.replace(tzinfo=None).isoformat()
    offset = value.isoformat()[len(clock) :]
    return (clock.rstrip("0") if "." in clock else clock) + offset.removesuffix(":00")


Time: GraphQLScalarType = cast(
    GraphQLScalarType,
    GraphQLScalarType(
        "Time",
        description="Time of day in PostgreSQL's text form, with its offset if it has one",
        serialize=_serialize_time,
        parse_value=str,
    ),
)

JSONScalar: GraphQLScalarType = cast(
    GraphQLScalarType,
    GraphQLScalarType(
        "JSON",
        description="Arbitrary JSON value",
        serialize=lambda v: v,
        parse_value=lambda v: v,
    ),
)


def _serialize_interval(value: object) -> str:  # object-ok: an engine's interval value, typed below
    """A driver hands an interval back as a ``timedelta`` (a ``relativedelta`` when it has months); an engine that renders it as text (a JSON
    result, a text-format column) has already produced its canonical ISO 8601 form. Anything else is
    a wrong type for this column and raises (graphql-core reports it as a field error)."""
    from datetime import timedelta

    from dateutil.relativedelta import relativedelta

    from provisa.core.ir_types import iso8601_duration

    if isinstance(value, (timedelta, relativedelta)):
        return iso8601_duration(value)
    if isinstance(value, str):
        return value
    raise TypeError(f"Interval cannot represent {type(value).__name__} value {value!r}")


Interval: GraphQLScalarType = cast(
    GraphQLScalarType,
    GraphQLScalarType(
        "Interval",
        description="Duration as an ISO 8601 duration string (e.g. P3DT4.000005S)",
        serialize=_serialize_interval,
        parse_value=str,
    ),
)

BigInt: GraphQLScalarType = cast(
    GraphQLScalarType,
    GraphQLScalarType(
        "BigInt",
        description="64-bit integer as string",
        serialize=str,
        parse_value=int,
    ),
)


def _serialize_canonical(kind: str, value: object) -> str:  # object-ok: an engine's value
    """A subtype's value is its PostgreSQL canonical text when it leaves its source (REQ-2171);
    anything else is a wrong type for this column and raises (a GraphQL field error)."""
    if isinstance(value, str):
        return value
    raise TypeError(f"{kind} cannot represent {type(value).__name__} value {value!r}")


def _subtype_scalar(name: str) -> GraphQLScalarType:
    return cast(
        GraphQLScalarType,
        GraphQLScalarType(
            name,
            description=f"{name} in PostgreSQL's canonical text form",
            serialize=lambda v: _serialize_canonical(name, v),
            parse_value=str,
        ),
    )


# The subtypes native GraphQL fits, read as their base type's scalar: a number, a string, JSON. The
# time of day is Time.
_NATIVE_SUBTYPES = frozenset({"oid", "money", "jsonb", "name", '"char"', "refcursor", "timetz"})

# The scalar a subtype is named by where it is not its name in the type's usual spelling.
_SCALAR_NAMES: dict[str, str] = {
    "inet": "IPAddress",
    "cidr": "CIDR",
    "macaddr": "MACAddress",
    "macaddr8": "MACAddress8",
    "xml": "XML",
    "lseg": "LineSegment",
    "varbit": "VarBit",
    "tsvector": "TsVector",
    "tsquery": "TsQuery",
    "gtsvector": "GtsVector",
    "jsonpath": "JsonPath",
}


def _scalar_name(subtype: str) -> str:
    if subtype in _SCALAR_NAMES:
        return _SCALAR_NAMES[subtype]
    return to_pascal_case(subtype.replace("multirange", "_multi_range").replace("range", "_range"))


#: One named scalar per subtype native GraphQL does not fit (REQ-2171).
SUBTYPE_SCALARS: dict[str, GraphQLScalarType] = {
    name: _subtype_scalar(_scalar_name(name)) for name in SUBTYPES if name not in _NATIVE_SUBTYPES
}

# --- Type mapping ---

_TYPE_MAP: dict[str, GraphQLScalarType] = cast(
    dict[str, GraphQLScalarType],
    {
        # String types
        "varchar": GraphQLString,
        "text": GraphQLString,  # views cast array/jsonb/json columns to text (see app.py)
        "char": GraphQLString,
        "bpchar": GraphQLString,  # postgres blank-padded char
        "name": GraphQLString,  # postgres internal identifier type
        "varbinary": GraphQLString,
        "bytea": GraphQLString,  # postgres binary (REQ-686 encrypted-at-rest columns)
        "blob": GraphQLString,  # sqlite / mysql binary storage class
        "bytes": GraphQLString,  # BigQuery's own binary column type name
        # REQ-1753: HANA's own SQL_TYPE_NAMEs, from SYS.TABLE_COLUMNS' DATA_TYPE_NAME (not an
        # ANSI/information_schema name) — hit live registering a saphana source's own NVARCHAR
        # column, the same class of gap array/list handling already covers for other engines.
        "nvarchar": GraphQLString,  # HANA unicode varchar — every HANA text column defaults to it
        "nclob": GraphQLString,  # HANA unicode CLOB, HANA's unbounded-text equivalent of "text"
        # Oracle's own ALL_TAB_COLUMNS.DATA_TYPE names (introspect.py's oracle native_columns
        # branch) — Oracle has no information_schema, so these never went through the ANSI
        # varchar/text names above. Hit live registering oracle's WIDGETS.NAME (VARCHAR2): the
        # Register Table form's column preview raised, blocking the row from ever appearing.
        # Not adding Oracle's CLOB/RAW/LONG here too: LONG already maps to BigInt above for
        # Databricks' BIGINT alias, and this is a single flat name->type map with no per-engine
        # namespace — a collision would silently break Databricks. Add only names confirmed live.
        "varchar2": GraphQLString,
        "nvarchar2": GraphQLString,
        "uuid": GraphQLString,
        "string": GraphQLString,  # OpenAPI JSON-Schema "string" (provisa.openapi.register._OPENAPI_TYPE_MAP)
        # Integer types
        "tinyint": GraphQLInt,
        "smallint": GraphQLInt,
        "int2": GraphQLInt,  # postgres smallint alias
        "integer": GraphQLInt,
        "int": GraphQLInt,
        "int4": GraphQLInt,  # postgres integer alias
        # Large integer
        "bigint": BigInt,
        "int8": BigInt,  # postgres bigint alias
        "int64": BigInt,  # BigQuery's own INFORMATION_SCHEMA.COLUMNS data_type for integers
        "long": BigInt,  # Databricks SQL's own name for BIGINT (DESCRIBE TABLE / INFORMATION_SCHEMA)
        # Floating point
        "real": GraphQLFloat,
        "float4": GraphQLFloat,  # postgres real alias
        "float": GraphQLFloat,  # canonical IR floating type (REQ-846)
        "double": GraphQLFloat,
        "float8": GraphQLFloat,  # postgres double precision alias
        # PostgreSQL's own spelling in information_schema: an ops table's Float column on a
        # PostgreSQL control plane (sla_breach_log.observed) is read as it.
        "double precision": GraphQLFloat,
        "float64": GraphQLFloat,  # BigQuery's own floating-point type name
        "decimal": GraphQLFloat,
        "numeric": GraphQLFloat,
        "bignumeric": GraphQLFloat,  # BigQuery's extended-precision numeric type
        "number": GraphQLFloat,  # OpenAPI JSON-Schema "number" (provisa.openapi.register._OPENAPI_TYPE_MAP)
        # Boolean
        "boolean": GraphQLBoolean,
        "bool": GraphQLBoolean,  # postgres boolean alias
        # Date/time
        "date": Date,
        "time": Time,
        "time with time zone": Time,
        "timetz": Time,  # postgres time with time zone alias
        "interval": Interval,
        "timestamp": DateTime,
        "timestamp with time zone": DateTime,
        "timestamptz": DateTime,  # postgres timestamp with time zone alias
        "datetime": DateTime,  # sqlite / mysql timestamp type name
        # JSON
        "json": JSONScalar,
        "jsonb": JSONScalar,
        # REQ-424: an embedding (pgvector's vector, and the IR type of a replica's embedding)
        "vector": GraphQLList(GraphQLNonNull(GraphQLFloat)),
        **SUBTYPE_SCALARS,  # REQ-2171
    },
)


def nested_column_graphql_type(column: Mapping) -> GraphQLScalarType | GraphQLList | None:
    """The GraphQL type of a registered column that is natively an array, a struct or a map at
    its source (REQ-1965), from its hidden attributes alone -- never from the spelling of a
    source type. An array of one primitive type is a list, nested to its depth, of the GraphQL
    type of its element; an element may be null, and a decimal or float element is a String
    (``typed_array_graphql_type``). Every other such column is the opaque JSON value. None for a column that is
    not natively nested (a character column's native type is none, REQ-1961)."""
    from provisa.core.native_types import natively_nested

    if not natively_nested(column.get("native_type")):
        return None
    typed = column_array_type(column.get("array_depth"), column.get("element_type"))
    if typed is None:
        return JSONScalar
    # REQ-2171: an array of a subtype is a list of its scalar; its element type is the base.
    subtype = element_subtype(column["native_type"], column.get("native_platform"))
    return typed_array_graphql_type(typed, subtype)


#: The array elements declared String (REQ-2171, amended 2026-12-11): the decimal and the floats.
_TEXT_ELEMENTS = frozenset({"numeric", "float", "double"})


def native_array_type(column: Mapping) -> str | None:  # REQ-2398
    """The PostgreSQL array type a registered column natively is at its source when its elements
    are no primitive (an enum's ``bench_mood[]``, a composite's ``bench_pair[]``, a json's): the
    type its eq and neq read a list as (``NativeArrayFilter``). None for any other column: a typed
    array (``typed_array_graphql_type``), a struct or a map, and an array a source other than
    PostgreSQL spells, whose type PostgreSQL does not name."""
    from provisa.core.native_types import natively_nested, parse_native_type
    from provisa.core.source_registry import engine_dialect

    native = column.get("native_type")
    if not natively_nested(native) or parse_native_type(native).kind != "array":
        return None
    if column_array_type(column.get("array_depth"), column.get("element_type")) is not None:
        return None
    platform = column.get("native_platform")
    if platform is None or engine_dialect(platform) != "postgres":
        return None
    return native.strip()


def typed_array_graphql_type(typed: ArrayType, subtype: str | None = None) -> GraphQLList:
    """The GraphQL type of a typed array (REQ-1965, amended 2026-11-11): a list, nested to its
    depth, of the GraphQL type of its element (``subtype``'s where the element is one). An
    element may be null. A decimal element, sized or not, and a float element are Strings
    (REQ-2171, amended 2026-12-11): a decimal's exact digits, a float's NaN, Infinity and
    -Infinity as PostgreSQL's output writes them, none of which a GraphQL Float holds."""
    declared: GraphQLScalarType | GraphQLList = (
        GraphQLString
        if typed.element.split("(", 1)[0] in _TEXT_ELEMENTS
        else column_type_to_graphql(subtype or typed.element)
    )
    for _ in range(typed.depth):
        declared = GraphQLList(declared)
    assert isinstance(declared, GraphQLList)  # depth >= 1
    return declared


def registered_graphql_type(data_type: str, subtype: str | None) -> GraphQLScalarType | GraphQLList:
    """The GraphQL type of a registered column of ``data_type``, a subtype's where it has one
    (REQ-2171). A numeric whose size the model records is a String: the exact digits it is
    served as (REQ-1961, amended 2026-11-23), as a sized numeric array element is."""
    from provisa.core.numeric_type import numeric_size

    if subtype is None and numeric_size(data_type) is not None:
        return GraphQLString
    return column_type_to_graphql(subtype or data_type)


def served_graphql_type(
    data_type: str, subtype: str | None, *, exact_decimals: bool
) -> GraphQLScalarType | GraphQLList:
    """The GraphQL type a registered column's values are served as (REQ-2171, JSON FORM SETTINGS):
    ``registered_graphql_type``, but for a sized numeric where ``exact_decimals`` is off, whose
    value is the JSON number of its digits: a Float, as an unsized numeric is. What a client gives
    (a filter's value, a mutation's) is the registered type under either value."""
    from provisa.core.numeric_type import numeric_size

    if not exact_decimals and subtype is None and numeric_size(data_type) is not None:
        return GraphQLFloat
    return registered_graphql_type(data_type, subtype)


def served_nested_graphql_type(
    column: Mapping, *, exact_decimals: bool
) -> GraphQLScalarType | GraphQLList | None:
    """The GraphQL type a natively nested column's values are served as (REQ-2171, JSON FORM
    SETTINGS): ``nested_column_graphql_type``, but for an array of decimals where
    ``exact_decimals`` is off, whose elements are Floats as a sized numeric column is."""
    declared = nested_column_graphql_type(column)
    if exact_decimals or not isinstance(declared, GraphQLList):
        return declared
    typed = column_array_type(column.get("array_depth"), column.get("element_type"))
    assert typed is not None  # a list is declared of a typed array alone
    if typed.element.split("(", 1)[0] != "numeric":
        return declared
    floats: GraphQLScalarType | GraphQLList = GraphQLFloat
    for _ in range(typed.depth):
        floats = GraphQLList(floats)
    assert isinstance(floats, GraphQLList)  # depth >= 1
    return floats


def registered_filter_type(data_type: str, subtype: str | None) -> GraphQLInputObjectType | None:
    """The filter a registered column of ``data_type`` is compared by, or None when it has none.
    A sized numeric is declared a String but compared as the ordered number it is (REQ-1961,
    amended 2026-11-23): ``DecimalFilter``, whose values are its exact digits."""
    from provisa.core.numeric_type import numeric_size

    if subtype is None and numeric_size(data_type) is not None:
        return DecimalFilter
    if (subtype or data_type).lower().strip() == "jsonb":
        return JSONBFilter  # REQ-2398: Hasura's jsonb operators, of jsonb alone as PostgreSQL's
    gql_type = column_type_to_graphql(subtype or data_type)
    scalar = gql_type.of_type if isinstance(gql_type, GraphQLList) else gql_type
    return FILTER_TYPE_MAP.get(scalar)  # type: ignore[arg-type]


def array_graphql_type(data_type: str) -> GraphQLScalarType | GraphQLList:  # REQ-1986, REQ-424
    """The GraphQL type of a parameter's argument or an embedding column: an array (a query
    vector, an embedding) is a list of its element type, where any other column of that type is
    a JSON column (REQ-1965)."""
    normalized = data_type.lower().strip()
    if normalized.startswith("array(") and normalized.endswith(")"):
        return GraphQLList(GraphQLNonNull(column_type_to_graphql(normalized[6:-1])))
    return column_type_to_graphql(data_type)


# Pure: a spelling always maps to the same shared type, and every column of every role's schema
# asks (a role's compile, a rebuild's warm-up): a repeated spelling is answered from the memo.
@functools.lru_cache(maxsize=4096)
def column_type_to_graphql(column_type: str) -> GraphQLScalarType | GraphQLList:  # REQ-010, REQ-306
    """Map the engine column type to a GraphQL scalar.

    Handles parameterized types like varchar(255), decimal(10,2). A type spelled as an array, a
    struct or a map is a JSON column (REQ-1965): the opaque JSON value. A list is declared from a
    column's hidden attributes (``nested_column_graphql_type``), never from this spelling.
    Raises ValueError for unmapped types.
    """
    from provisa.core.native_types import parse_native_type

    normalized = column_type.lower().strip()

    # Check exact match first
    if normalized in _TYPE_MAP:
        return _TYPE_MAP[normalized]

    # Handle parameterized types: varchar(255) → varchar, decimal(10,2) → decimal
    base = normalized.split("(")[0].strip()
    if base in _TYPE_MAP:
        return _TYPE_MAP[base]

    if parse_native_type(normalized).nested:
        return JSONScalar

    # Any other spelling an engine or a source reports (``character varying``, ``character``,
    # ``timestamp without time zone``, a ServiceNow table's): the product's one type vocabulary
    # names it, as the Arrow catalog's map does (core.catalog_types).
    canonical = _canonical(normalized)
    if canonical in _TYPE_MAP:
        return _TYPE_MAP[canonical]

    raise ValueError(f"Unmapped the engine type: {column_type!r}")


def _canonical(column_type: str) -> str:
    """The type vocabulary's name for ``column_type`` (REQ-2171: text when it names none)."""
    from provisa.core.ir_types import to_ir

    return to_ir(column_type)


# --- Filter input types (shared across all schemas) ---


def _filter_fields(scalar: GraphQLScalarType) -> dict[str, GraphQLInputField]:
    """Base comparison fields for a scalar type."""
    return {
        "eq": GraphQLInputField(scalar),
        "neq": GraphQLInputField(scalar),
        "in": GraphQLInputField(GraphQLList(GraphQLNonNull(scalar))),
        "nin": GraphQLInputField(GraphQLList(GraphQLNonNull(scalar))),  # REQ-2398
        "is_null": GraphQLInputField(GraphQLBoolean),
    }


def _ordered_filter_fields(scalar: GraphQLScalarType) -> dict[str, GraphQLInputField]:
    """Comparison fields for ordered types (adds gt/gte/lt/lte)."""
    fields = _filter_fields(scalar)
    fields.update(
        {
            "gt": GraphQLInputField(scalar),
            "gte": GraphQLInputField(scalar),
            "lt": GraphQLInputField(scalar),
            "lte": GraphQLInputField(scalar),
        }
    )
    return fields


def _string_filter_fields(scalar: GraphQLScalarType) -> dict[str, GraphQLInputField]:
    """Comparison fields for a value read as a string (adds like/ilike)."""
    return {
        **_ordered_filter_fields(scalar),
        "like": GraphQLInputField(GraphQLString),
        # REQ-2136: LIKE with case ignored, the rule the UI's search matches by.
        "ilike": GraphQLInputField(GraphQLString),
        # REQ-2398: Hasura v2's other pattern operators, each a PostgreSQL predicate.
        **{op: GraphQLInputField(GraphQLString) for op in PATTERN_OPERATORS},
    }


#: REQ-2398: the pattern operators beyond like and ilike, each a string pattern: NOT LIKE, NOT
#: ILIKE, SIMILAR TO, its negation, and the POSIX matches ~, ~*, !~ and !~*.
PATTERN_OPERATORS: tuple[str, ...] = (
    "nlike",
    "nilike",
    "similar",
    "nsimilar",
    "regex",
    "iregex",
    "nregex",
    "niregex",
)


StringFilter = GraphQLInputObjectType("StringFilter", lambda: _string_filter_fields(GraphQLString))

IntFilter = GraphQLInputObjectType("IntFilter", lambda: _ordered_filter_fields(GraphQLInt))

BigIntFilter = GraphQLInputObjectType("BigIntFilter", lambda: _ordered_filter_fields(BigInt))

FloatFilter = GraphQLInputObjectType("FloatFilter", lambda: _ordered_filter_fields(GraphQLFloat))

#: A sized numeric's comparisons (REQ-1961, amended 2026-11-23): ordered, each value the string of
#: its exact digits, compared as a number (compiler.sql_where binds it as a decimal).
DecimalFilter = cast(
    GraphQLInputObjectType,
    GraphQLInputObjectType("DecimalFilter", lambda: _ordered_filter_fields(GraphQLString)),
)

BooleanFilter = GraphQLInputObjectType(
    "BooleanFilter",
    lambda: {
        "eq": GraphQLInputField(GraphQLBoolean),
        "is_null": GraphQLInputField(GraphQLBoolean),
    },
)

DateFilter = GraphQLInputObjectType("DateFilter", lambda: _ordered_filter_fields(Date))

DateTimeFilter = GraphQLInputObjectType("DateTimeFilter", lambda: _ordered_filter_fields(DateTime))

TimeFilter = GraphQLInputObjectType("TimeFilter", lambda: _string_filter_fields(Time))

IntervalFilter = GraphQLInputObjectType("IntervalFilter", lambda: _ordered_filter_fields(Interval))

JSONFilter = GraphQLInputObjectType(
    "JSONFilter",
    lambda: {
        "is_null": GraphQLInputField(GraphQLBoolean),
    },
)

#: REQ-2398: a jsonb column's comparisons, Hasura's jsonb_comparison_exp: equality of a JSON
#: value (jsonb compares documents), containment either way (@>, <@) of one, and its top-level
#: keys (?, ?|, ?&).
JSONBFilter = cast(
    GraphQLInputObjectType,
    GraphQLInputObjectType(
        "JSONBFilter",
        lambda: {
            "eq": GraphQLInputField(JSONScalar),
            "neq": GraphQLInputField(JSONScalar),
            "is_null": GraphQLInputField(GraphQLBoolean),
            "contains": GraphQLInputField(JSONScalar),
            "contained_in": GraphQLInputField(JSONScalar),
            "has_key": GraphQLInputField(GraphQLString),
            "has_keys_any": GraphQLInputField(GraphQLList(GraphQLNonNull(GraphQLString))),
            "has_keys_all": GraphQLInputField(GraphQLList(GraphQLNonNull(GraphQLString))),
        },
    ),
)

#: REQ-2398: each typed array's filter, by its name: one instance per name in a process, as every
#: other filter is one.
#: REQ-2398: an array of a non-primitive element (``native_array_type``), PostgreSQL's own: equality
#: either way of a JSON list of its elements, each its PostgreSQL text (an enum's label, a
#: composite's ``(1,x)``) or null, compared element by element in order as the native array.
NativeArrayFilter = cast(
    GraphQLInputObjectType,
    GraphQLInputObjectType(
        "NativeArrayFilter",
        lambda: {
            "eq": GraphQLInputField(JSONScalar),
            "neq": GraphQLInputField(JSONScalar),
            "is_null": GraphQLInputField(GraphQLBoolean),
        },
    ),
)

_ARRAY_FILTERS: dict[str, GraphQLInputObjectType] = {}


def array_filter_type(array_type: GraphQLList) -> GraphQLInputObjectType:
    """A typed array column's comparisons (REQ-2398): equality either way (=, <>, element by
    element in order) and containment either way (@>, <@) of a list of the column's element
    type, as the column itself is declared (``typed_array_graphql_type``).
    Named by its element and depth: ``IntArrayFilter``, ``IntArrayArrayFilter``."""
    element: GraphQLList | GraphQLScalarType = array_type
    depth = 0
    while isinstance(element, GraphQLList):
        element = element.of_type
        depth += 1
    name = f"{element.name}{'Array' * depth}Filter"
    found = _ARRAY_FILTERS.get(name)
    if found is None:
        found = cast(
            GraphQLInputObjectType,
            GraphQLInputObjectType(
                name,
                lambda: {
                    "eq": GraphQLInputField(array_type),
                    "neq": GraphQLInputField(array_type),
                    "is_null": GraphQLInputField(GraphQLBoolean),
                    "contains": GraphQLInputField(array_type),
                    "contained_in": GraphQLInputField(array_type),
                },
            ),
        )
        _ARRAY_FILTERS[name] = found
    return found


def _subtype_filter(scalar: GraphQLScalarType) -> GraphQLInputObjectType:
    """A subtype's comparators are a string's until J315 gives a type its own (REQ-2171)."""
    return cast(
        GraphQLInputObjectType,
        GraphQLInputObjectType(f"{scalar.name}Filter", lambda: _string_filter_fields(scalar)),
    )


# Map GraphQL scalar → filter input type
FILTER_TYPE_MAP: dict[GraphQLScalarType, GraphQLInputObjectType] = cast(
    dict[GraphQLScalarType, GraphQLInputObjectType],
    {
        GraphQLString: StringFilter,
        GraphQLInt: IntFilter,
        BigInt: BigIntFilter,
        GraphQLFloat: FloatFilter,
        GraphQLBoolean: BooleanFilter,
        Date: DateFilter,
        DateTime: DateTimeFilter,
        Time: TimeFilter,
        Interval: IntervalFilter,
        JSONScalar: JSONFilter,
        **{scalar: _subtype_filter(scalar) for scalar in SUBTYPE_SCALARS.values()},
    },
)


# Postgres -> physical engine type map for the OTel ops schema DDL (REQ-016). Neutral home so both
# the engine ops writer and generic boot import it without reaching into an engine-impl module.
OPS_PG_TO_PHYSICAL: dict[str, str] = {
    "text": "VARCHAR",
    "bigint": "BIGINT",
    "integer": "INTEGER",
    "float8": "DOUBLE",
    "date": "DATE",
    "boolean": "BOOLEAN",
    # REQ-1435: microseconds is the resolution the compactor writes (jobs._PA_TO_PHYSICAL) and the
    # one every store in the lane keeps, so the ops DDL and the registered column agree on it.
    "timestamp": "TIMESTAMP(6)",
}
