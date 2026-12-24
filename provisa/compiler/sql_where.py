# Copyright (c) 2026 Kenneth Stott
# Canary: 8dbd2b8b-4354-4af2-a56d-8690d9488a23
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""WHERE/ORDER BY compilation and field-argument helpers for sql_gen.

Leaf layer: turns GraphQL field args into SQL WHERE/ORDER BY fragments and
extracts limit/offset/lateral-force flags. No dependency on sql_gen or
sql_selection.
"""

from __future__ import annotations

import fnmatch as _fnmatch
import glob as _glob
import json as _json
import operator as _operator
import re as _re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlglot.expressions as exp
from graphql import (
    BooleanValueNode,
    EnumValueNode,
    FieldNode,
    FloatValueNode,
    GraphQLList,
    IntValueNode,
    ListValueNode,
    NullValueNode,
    ObjectValueNode,
    StringValueNode,
    VariableNode,
)

from provisa.compiler.naming import (
    compiled_logical,
    compiled_operator,
    compiled_order_direction,
)
from provisa.compiler.params import ParamCollector, ValueRead, same_use, used_value
from provisa.compiler.sql_literals import literal_expr
from provisa.compiler.sql_nodes import (
    _VIRTUAL_COLS,
    Hop,
    all_of,
    col,
    join_sides,
    param,
    str_value,
    table_node,
)
from provisa.compiler.sql_types import (
    CompilationContext,
    JoinMeta,
    StatementSources,
    WhereValues,
    is_json_type,
    key_list,
)
from provisa.compiler.sql_rewrite import join_equality, join_operand
from provisa.core.domain_policy import KEY_MARK, trusted_mark

#: meta.registered_tables' virtual column: each registration's table name as queried, the value
#: its table's _name_ holds (compiler.context._register_meta_synthetic_joins).
META_QUERY_NAME = "table_query_name"
#: The virtual columns: served with a table to every role that reads it, as GraphQL serves them,
#: and answered by the lowering (sql_rewrite._lower_virtual_columns), never by the source.
SERVED_WITH_EVERY_TABLE = _VIRTUAL_COLS | {META_QUERY_NAME}


#: The mark on the condition :func:`in_clear` writes, by which governance knows it (REQ-259).
IN_CLEAR = trusted_mark("provisa_in_clear")


class InClear(str):  # REQ-259
    """The name of a where field that keeps the rows whose ``field`` the reader reads in clear.
    Provisa's own reads write it (``api.data.federation``), after the document is validated. It is
    known by this type, never by its text, so no name a client sends is one."""

    field: str

    def __new__(cls, field: str) -> InClear:
        made = super().__new__(cls, f"in clear {field}")
        made.field = field
        return made


def in_clear(column: exp.Column) -> exp.Expr:  # REQ-259
    """The condition that a row reads ``column`` in clear, for governance to answer
    (``stage2._clear_reads``). Its text carries this process's key mark, so the statement is never
    kept as one a client could write."""
    condition = exp.EQ(this=column, expression=exp.Literal.string(f"{KEY_MARK}in_clear"))
    condition.meta[IN_CLEAR] = True
    return condition


def _parameter_column_of(argument: str, names: Mapping[str, str]) -> str:  # REQ-1986
    """The parameter column a native argument fills. The schema names the
    argument by the parameter's alias where it has one, else its own name, and ``_<name>`` when
    ``<name>`` is also one of the field's own (schema_gen ``_build_native_filter_args``): each is
    a name the parameter is bound under (``names``, core.parameters.parameter_names)."""
    from provisa.core.parameters import NF_PREFIX, parameter_column

    column = parameter_column(names, argument)
    if column is None and argument.startswith("_"):
        # ``_<name>``: the name a parameter whose own is one of the field's is offered under.
        column = parameter_column(names, f"{NF_PREFIX}{argument[1:]}")
    if column is None:
        raise ValueError(f"argument {argument!r} is not a parameter of the table")
    return column


def native_args(  # REQ-1986
    args: dict, standard: frozenset[str], names: Mapping[str, str], types: Mapping[str, str]
) -> dict:
    """A root field's native arguments (a table's parameters, every argument but ``standard``),
    by parameter name. ``names``: every name the table's parameters are bound under
    (``CompilationContext.parameter_names``); ``types``: each parameter column's type
    (``CompilationContext.native_filter_columns``). An array parameter (a query vector) given one
    element is the list of it, as its argument is declared a list (REQ-2398)."""
    from provisa.compiler.type_map import array_graphql_type
    from provisa.core.parameters import parameter_name

    given: dict = {}
    for argument, value in args.items():
        if argument in standard:
            continue
        column = _parameter_column_of(argument, names)
        listed = isinstance(array_graphql_type(types[column]), GraphQLList)
        given[parameter_name({"column_name": column})] = _as_list(value, 1 if listed else 0)
    return given


def native_arg_conditions(  # REQ-1986, REQ-913
    api_args: dict, alias: str | None = None
) -> list[exp.Expr]:
    """Each parameter (by name, from ``native_args``) as ``_nf_<name> = <literal>`` -- the
    predicate nf_extractor takes back out of the statement before the engine runs it, and the
    SQL/CQL preview shows."""
    conditions: list[exp.Expr] = []
    for k, v in api_args.items():
        if isinstance(v, bool):
            value: exp.Expr = exp.Boolean(this=v)
        elif isinstance(v, (int, float)):
            value = exp.Literal.number(v)
        else:
            value = literal_expr(v)
        conditions.append(exp.EQ(this=col(f"_nf_{k}", alias), expression=value))
    return conditions


# --- Build CompilationContext from SchemaInput ---


def _extract_value(
    node: object,  # object-ok: truly-any GraphQL AST value node
    variables: dict | None,
    used: Callable[[str | None, Any], Any] = used_value,
) -> object:  # object-ok: truly-any payload — GraphQL AST value nodes and Python primitives unified
    """Extract a Python value from a GraphQL AST value node, for one use of it: what the compiler
    then does with it is recorded where a caller asks (``params.recorded_uses``). A caller that
    uses none of its values passes ``params.value_as_given``."""
    if isinstance(node, StringValueNode):
        return used(None, node.value)
    if isinstance(node, IntValueNode):
        return used(None, int(node.value))
    if isinstance(node, FloatValueNode):
        return used(None, float(node.value))
    if isinstance(node, BooleanValueNode):
        return node.value
    if isinstance(node, EnumValueNode):
        return node.value
    if isinstance(node, NullValueNode):
        return None
    if isinstance(node, ListValueNode):
        return [_extract_value(v, variables, used) for v in node.values]
    if isinstance(node, ObjectValueNode):
        return {f.name.value: _extract_value(f.value, variables, used) for f in node.fields}
    if isinstance(node, VariableNode):
        var_name = node.name.value
        if variables and var_name in variables:
            return used(var_name, variables[var_name])
        raise ValueError(f"Variable ${var_name} not provided")
    raise ValueError(f"Unsupported value node type: {type(node).__name__}")


# --- WHERE clause compilation ---


_ISO_DATE_RE = _re.compile(
    r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?$"
)


def _timestamp_literal_or_param(
    val: object,  # object-ok: truly-any payload — caller may pass str, int, float, bool, None
    collector: ParamCollector,
) -> exp.Expr:
    """A TIMESTAMP literal if val is an ISO date, otherwise a parameter.

    Accepts: 2000-01-01, 2000-01-01T00:00:00, 2000-01-01 00:00:00,
             2000-01-01T00:00:00Z, 2000-01-01T00:00:00+05:30
    With a zone, its name follows the value in the literal (Z is UTC): TIMESTAMP '... UTC'.
    """
    if isinstance(val, str) and _ISO_DATE_RE.match(val):
        normalized = val.replace("T", " ")
        # Check for timezone suffix
        tz_match = _re.search(r"(Z|[+-]\d{2}:?\d{2})$", normalized)
        if tz_match:
            tz = tz_match.group(1)
            base = normalized[: tz_match.start()].strip()
            if tz == "Z":
                tz = "UTC"
            normalized = f"{base} {tz}"
        return exp.Cast(this=exp.Literal.string(normalized), to=exp.DataType.build("TIMESTAMP"))
    return param(collector, val)


_TEXT_BOUND_CASTS = {
    "timestamp": "TIMESTAMP",
    "datetime": "TIMESTAMP",
    "timestamp with time zone": "TIMESTAMPTZ",
    "timestamptz": "TIMESTAMPTZ",
    "date": "DATE",
    "time": "TIME",
    "time with time zone": "TIMETZ",
    "timetz": "TIMETZ",
    "uuid": "UUID",
}
_TYPE_PRECISION_RE = _re.compile(r"\s*\([^)]*\)")
_ISO_T_SEPARATOR_RE = _re.compile(r"^(\d{4}-\d{2}-\d{2})T")


def text_cast(data_type: str | None) -> str | None:
    """The SQL type a text value compared with a column of registered ``data_type`` is cast to,
    or None when the column takes the value as it is (or its type is not known)."""
    if data_type is None:
        return None
    return _TEXT_BOUND_CASTS.get(_TYPE_PRECISION_RE.sub("", data_type.lower()).strip())


def _value_type(data_type: str | None) -> exp.DataType | None:
    """The type a text value compared with a column of registered ``data_type`` is cast to, or
    None when the column takes the value as it is: ``text_cast``'s, and for a type naming none of
    the IR's (a composite, an enum or a domain a design names by the source's own name) that name.
    PostgreSQL reads a value compared with a composite as an anonymous record, which it cannot
    take; cast to the column's type, it is read as the composite's text (REQ-2398, Hasura's _eq)."""
    named = text_cast(data_type)
    if named is not None:
        return exp.DataType.build(named)
    if data_type is None:
        return None
    from provisa.core.ir_types import is_ir_type

    if is_ir_type(data_type):
        return None
    return exp.DataType.build(data_type, dialect="postgres", udt=True)


def exact_decimal_value(
    val: object,  # object-ok: truly-any payload — caller may pass str, int, float, bool, None
    data_type: str | None,
) -> Any:  # noqa: ANN401 -- the value as given (any filter value), or the Decimal its digits are
    """``val`` as a column of registered ``data_type`` takes it: a sized numeric is served and
    declared as the string of its exact digits (REQ-1961, amended 2026-11-23), and a string sent
    for one is the decimal those digits are, so it compares and writes as a number. Raises
    ValueError for a string that is not a finite decimal."""
    from provisa.core.numeric_type import numeric_size

    if not isinstance(val, str) or data_type is None or numeric_size(data_type) is None:
        return val
    try:
        return same_use(val, decimal_digits(val))
    except ValueError as refused:
        raise ValueError(f"{refused} for a {data_type} column") from None


def decimal_digits(val: str) -> Decimal:
    """The finite decimal the digits of ``val`` spell, as a sized numeric's filter value is read
    (REQ-1961). Raises ValueError for a string that is not a finite decimal."""
    try:
        exact = Decimal(val.strip())
    except InvalidOperation:
        raise ValueError(f"{val!r} is not a number") from None
    if not exact.is_finite():
        raise ValueError(f"{val!r} is not a finite number")
    return exact


def timestamp_text(val: str) -> str:
    """``val`` as a timestamp compared with a column of a timestamp type is bound: ISO 8601's 'T'
    separator is not accepted by every engine's text-to-timestamp cast, so a space stands in its
    place. PostgreSQL reads the two alike."""
    return _ISO_T_SEPARATOR_RE.sub(r"\1 ", val)


@dataclass(frozen=True)
class ExactDecimal:
    """How a filter value of a sized numeric column is read (``ValueRead``)."""

    data_type: str

    def __call__(self, value: Any) -> Any:
        return exact_decimal_value(value, self.data_type)


@dataclass(frozen=True)
class TimestampText:
    """How a filter value of a timestamp column is read (``ValueRead``): :func:`timestamp_text`."""

    def __call__(self, value: Any) -> Any:
        return timestamp_text(value) if isinstance(value, str) else value


def _value_read(data_type: str | None, cast_type: exp.DataType | None) -> ValueRead | None:
    """How a value compared with a column of registered ``data_type`` (``cast_type`` its
    :func:`_value_type`) is read to be bound; None: it is bound as given."""
    from provisa.core.numeric_type import numeric_size

    if data_type is not None and numeric_size(data_type) is not None:
        return ExactDecimal(data_type)
    if cast_type is not None and cast_type.is_type(
        exp.DataType.Type.TIMESTAMP, exp.DataType.Type.TIMESTAMPTZ
    ):
        return TimestampText()
    return None


def _comparison_value(
    val: object,  # object-ok: truly-any payload — caller may pass str, int, float, bool, None
    collector: ParamCollector,
    cast_type: exp.DataType | None,
    read: ValueRead | None,
    typed: bool = False,
) -> exp.Expr:
    """What a comparison value is compared as: bound as ``read`` makes it, and cast to
    ``cast_type`` when it is text for a typed column, else bound as it is. ``typed``: the column's
    type is registered. A value already written as an expression (a money's amount,
    ``_money_amount``) is compared as it is.

    REQ-1877 (amended 2026-12-14, DATES, TIMESTAMPS AND UUIDS ARE VALUES TOO): an ISO date,
    timestamp or UUID is bound as its column's own type, like any other value, so statements that
    differ only in it are one. Only text compared with a column of no registered type is read
    as ``_timestamp_literal_or_param`` reads it: an ISO date is written into the statement."""
    if isinstance(val, exp.Expr):
        return val
    if cast_type is not None and isinstance(val, str):
        return exp.Cast(this=param(collector, val, read), to=cast_type.copy())
    if read is not None or typed:
        return param(collector, val, read)
    return _timestamp_literal_or_param(val, collector)


def _refuse_null(
    name: str,
    val: object,  # object-ok: a where value as the request gave it
) -> None:
    """Refuse a null given to operator ``name`` where it can be neither compared nor a JSON value:
    read as a list, a flag, a pattern's text or a key, it would keep rows nobody asked for."""
    if val is None and compiled_operator(name) in _TAKES_NO_NULL:
        raise ValueError(f"operator {name!r} takes no null")


def _like_glob(name: str, pattern: str) -> str:
    """The LIKE pattern given to operator ``name`` as the fnmatch glob that matches the same
    values: ``%`` any run, ``_`` any one character, a backslash the character after it itself,
    every other character itself."""
    glob: list[str] = []
    chars = iter(pattern)
    for char in chars:
        if char == "%":
            glob.append("*")
        elif char == "_":
            glob.append("?")
        elif char == "\\":
            escaped = next(chars, None)
            if escaped is None:  # PostgreSQL's 22025
                raise ValueError(f"operator {name!r}: the pattern {pattern!r} ends in its escape")
            glob.append(_glob.escape(escaped))
        else:
            glob.append(_glob.escape(char))
    return "".join(glob)


def _as_list(
    given: Any,  # noqa: ANN401 -- a where value as the request gave it
    depth: int = 1,
) -> Any:  # noqa: ANN401 -- the value, or the list it stands for
    """``given`` as GraphQL's input coercion reads it for a list nested to ``depth``: a single
    value is the list of it, at each depth; a null is null. ``depth`` 0 is no list's."""
    if depth == 0 or given is None:
        return given
    items = given if isinstance(given, list) else [given]
    return [_as_list(item, depth - 1) for item in items]


#: The operators whose value is a list whatever their column's type.
_TAKES_A_LIST = frozenset({"in", "nin", "has_keys_any", "has_keys_all"})
#: The operators whose value is an array column's own: a list nested to its depth (REQ-2398).
_TAKES_AN_ARRAY = frozenset({"eq", "neq", "contains", "contained_in"})


def _list_depth(op: str, array_type: str | None) -> int:
    """How deep a list operator ``op`` takes of a column (``array_type``: a typed array column's
    IR array type, ``integer[][]``), as the schema declares it (type_map); 0 for no list."""
    if op in _TAKES_A_LIST:
        return 1
    if array_type is not None and op in _TAKES_AN_ARRAY:
        return array_type.count("[]")
    return 0


def _listed(
    vv: str,
    given: Any,  # noqa: ANN401 -- a where value as the request gave it
) -> bool | None:
    """``vv IN given``: unknown where it is none of its values and one is null."""
    values = _as_list(given)
    if vv in [str(v) for v in values if v is not None]:
        return True
    return None if None in values else False


def _virtual_col_holds(
    vv: str,
    name: str,
    val: Any,  # noqa: ANN401 -- a where value as the request gave it
) -> bool | None:
    """Whether a column holding ``vv`` satisfies operator ``name`` of ``val``; None for SQL's
    unknown, what a comparison with null is."""
    op = compiled_operator(name)  # REQ-194: Hasura's _eq is eq
    _refuse_null(name, val)
    if op not in _VIRTUAL_COL_OPERATORS:
        # REQ-2398: an operator with no exact answer here (a POSIX or SIMILAR TO pattern, read
        # by PostgreSQL's own engine) is refused by name: dropping it would read wider.
        raise ValueError(f"operator {name!r} is not offered on a virtual column")
    if op == "is_null":
        return not val  # a table always has its name and its domain
    if op in ("in", "nin"):  # REQ-2398
        listed = _listed(vv, val)
        return listed if op == "in" or listed is None else not listed
    if val is None:
        return None
    if op in _VALUE_TESTS:
        return _VALUE_TESTS[op](vv, str(val))
    glob = _like_glob(name, str(val))
    if op in ("ilike", "nilike"):  # REQ-2136, REQ-2398: LIKE with case ignored
        return _fnmatch.fnmatchcase(vv.lower(), glob.lower()) is (op == "ilike")
    return _fnmatch.fnmatchcase(vv, glob) is (op == "like")


def _compile_virtual_col_filter(
    vv: str,
    filter_obj: dict,
) -> list[exp.Expr]:
    """Compile filter predicates for a virtual column against its compile-time value: each what
    the same operator answers of a column that holds ``vv`` (:func:`_virtual_col_holds`)."""
    held = [_virtual_col_holds(vv, name, val) for name, val in filter_obj.items()]
    # Unknown is written as a comparison with null, which every engine reads: it keeps no row,
    # and neither does its NOT.
    return [
        exp.EQ(this=literal_expr(vv), expression=exp.Null()) if h is None else exp.Boolean(this=h)
        for h in held
    ]


#: Each comparison operator's answer of two texts.
_VALUE_TESTS: dict[str, Callable[[str, str], bool]] = {
    "eq": _operator.eq,
    "neq": _operator.ne,
    "gt": _operator.gt,
    "gte": _operator.ge,
    "lt": _operator.lt,
    "lte": _operator.le,
}

#: The operators a virtual column answers; any other is refused by name.
_VIRTUAL_COL_OPERATORS = frozenset(
    {*_VALUE_TESTS, "in", "nin", "like", "nlike", "ilike", "nilike", "is_null"}
)


#: Each comparison operator's node.
_COMPARISONS: dict[str, type[exp.Binary]] = {
    "eq": exp.EQ,
    "neq": exp.NEQ,
    "gt": exp.GT,
    "gte": exp.GTE,
    "lt": exp.LT,
    "lte": exp.LTE,
}


def _similar_are(op: str, pattern: str) -> str:
    """The ARE PostgreSQL matches for SIMILAR TO ``pattern`` (REQ-2398); a pattern PostgreSQL
    rejects, or one no engine's regex can express, is refused naming ``op``."""
    from provisa.transpiler import are_re2

    try:
        return are_re2.similar_to(pattern)
    except are_re2.AreError as error:
        raise ValueError(f"operator {op!r}: {error.message}") from None
    except are_re2.NoForm as missing:
        raise ValueError(f"operator {op!r} has no form of {missing.why}") from None


#: REQ-2398: each pattern operator beyond like and ilike -> its node and whether it is negated.
#: SIMILAR TO is ~ of the ARE PostgreSQL writes of its pattern (``_similar_are``).
_PATTERN_MATCHES: dict[str, tuple[type[exp.Binary], bool]] = {
    "similar": (exp.RegexpLike, False),
    "nsimilar": (exp.RegexpLike, True),
    "regex": (exp.RegexpLike, False),
    "iregex": (exp.RegexpILike, False),
    "nregex": (exp.RegexpLike, True),
    "niregex": (exp.RegexpILike, True),
}

#: REQ-2398: jsonb's top-level key tests: ?, ?| and ?&.
_KEY_TESTS: dict[str, type[exp.Binary]] = {
    "has_key": exp.JSONBContainsTopKey,
    "has_keys_any": exp.JSONBContainsAnyTopKeys,
    "has_keys_all": exp.JSONBContainsAllTopKeys,
}

#: The operators whose value is no comparison's and no JSON value (``_refuse_null``).
_TAKES_NO_NULL = frozenset({"in", "nin", "is_null", *_PATTERN_MATCHES, *_KEY_TESTS})


def _require_jsonb(column: exp.Expr, op: str, data_type: str | None) -> None:
    """Refuse jsonb operator ``op`` on a column that is no JSON column (REQ-2398). The schema
    offers it on jsonb alone (``type_map.JSONBFilter``); a jsonb column's registered type is
    jsonb, or json with jsonb its subtype."""
    if not is_json_type(data_type):
        raise ValueError(
            f"operator {op!r} takes a jsonb column; {column.sql(dialect='postgres')} is "
            f"{data_type or 'of no registered type'}"
        )


def _array_value(
    val: object,  # object-ok: a list of the array's elements, nested to its depth
    collector: ParamCollector,
) -> exp.Expr:
    """A list of a where's array comparison as an ARRAY of its elements, each bound."""
    if isinstance(val, list):
        return exp.Array(expressions=[_array_value(v, collector) for v in val])
    return param(collector, val)


def _containment(  # REQ-2398
    column: exp.Expr,
    op: str,
    val: object,  # object-ok: a JSON value, or a list of the array's elements
    collector: ParamCollector,
    data_type: str | None,
    array_type: str | None,
) -> exp.Expr:
    """``column @> value`` (contains) or ``column <@ value`` (contained_in): of a typed array, the
    list cast to the column's IR array type; of a jsonb column, the JSON value as jsonb.

    An array's is written as the catalog function of its operator (arraycontains,
    arraycontained), the name the polyfill grid holds each engine's exact form or refusal of
    (REQ-2236): NULL elements are never equal, as in PostgreSQL."""
    if array_type is not None:
        if not isinstance(val, list):
            raise ValueError(f"operator {op!r} on an array column takes a list")
        value = exp.cast(
            _array_value(val, collector), exp.DataType.build(array_type, dialect="postgres")
        )
        name = "arraycontains" if op == "contains" else "arraycontained"
        return exp.Anonymous(this=name, expressions=[column.copy(), value])
    _require_jsonb(column, op, data_type)
    node = exp.ArrayContainsAll if op == "contains" else exp.ArrayContainedBy
    value = exp.cast(
        literal_expr(_json.dumps(val, separators=(",", ":"))),
        exp.DataType.build("JSONB", dialect="postgres"),
    )
    return node(this=column.copy(), expression=value)


def _array_equality(  # REQ-2398
    column: exp.Expr,
    op: str,
    val: object,  # object-ok: a list of the array's elements, nested to its depth
    collector: ParamCollector,
    array_type: str,
) -> exp.Expr:
    """``column = value`` (eq) or ``column <> value`` (neq) of a typed array: the list cast to the
    column's IR array type, compared element by element in order.

    Written as the catalog function of its operator (array_eq, array_ne), the name the polyfill
    grid holds each engine's exact form or refusal of (REQ-2236): a NULL element equal to a NULL
    element, as in PostgreSQL."""
    if not isinstance(val, list):
        raise ValueError(f"operator {op!r} on an array column takes a list")
    value = exp.cast(
        _array_value(val, collector), exp.DataType.build(array_type, dialect="postgres")
    )
    name = "array_eq" if op == "eq" else "array_ne"
    return exp.Anonymous(this=name, expressions=[column.copy(), value])


def _native_array_text(
    val: object,  # object-ok: a where's list of an array's elements' texts, as the request gave it
    column: str,
) -> str:
    """PostgreSQL's array input of ``val``, a list of an array's elements, each its PostgreSQL
    text or null (REQ-2398): every element quoted, so a comma, a brace, a quote or the word NULL
    in one is that element's own; null is NULL. Anything else is refused by name."""
    if not isinstance(val, list):
        raise ValueError(f"the equality of array column {column!r} takes a list")
    parts: list[str] = []
    for element in val:
        if element is None:
            parts.append("NULL")
        elif isinstance(element, str):
            parts.append('"' + element.replace("\\", "\\\\").replace('"', '\\"') + '"')
        else:
            raise ValueError(
                f"an element of array column {column!r} is its text or null, not {element!r}"
            )
    return "{" + ",".join(parts) + "}"


def _native_array_filter(  # REQ-2398
    column: exp.Expr,
    filter_obj: dict,
    collector: ParamCollector,
    native_array: str,
    name: str,
) -> list[exp.Expr]:
    """The predicates of a column natively PostgreSQL's array of a non-primitive element (an
    enum's, a composite's: type_map.NativeArrayFilter): eq and neq of a list of its elements'
    texts, read as ``native_array`` by PostgreSQL's array input and compared element by element
    in order (array_eq, array_ne: a NULL element equal to a NULL element), and is_null.

    Only PostgreSQL holds such a type: the polyfill grid refuses the comparison by name on every
    other engine (REQ-2236, polyfill.arrays)."""
    parts: list[exp.Expr] = []
    for op_name, val in filter_obj.items():
        op = compiled_operator(op_name)
        if op in ("eq", "neq"):
            value = exp.Cast(
                this=param(collector, _native_array_text(val, name)),
                to=exp.DataType.build(native_array, dialect="postgres", udt=True),
            )
            function = "array_eq" if op == "eq" else "array_ne"
            parts.append(exp.Anonymous(this=function, expressions=[column.copy(), value]))
        elif op == "is_null":
            parts.extend(_compile_column_filter(column, {op_name: val}, collector))
        else:
            raise ValueError(f"operator {op_name!r} does not compare array column {name!r}")
    return parts


def _compile_column_filter(
    column: exp.Expr,
    filter_obj: dict,
    collector: ParamCollector,
    data_type: str | None = None,
    array_type: str | None = None,
) -> list[exp.Expr]:
    """Compile filter predicates on ``column`` (a column or an aggregate of one). ``data_type``
    is its registered type when known: a text value compared with a typed column is cast to its
    type (``text_cast``). ``array_type`` is a typed array column's IR array type (REQ-2398), to
    which a list it is compared with is cast. Each predicate takes its own copy of ``column``."""
    cast_type = _value_type(data_type)
    read = _value_read(data_type, cast_type)
    parts: list[exp.Expr] = []
    for name, val in filter_obj.items():
        op = compiled_operator(name)  # REQ-194: Hasura's _eq is eq
        _refuse_null(name, val)
        val = _as_list(val, _list_depth(op, array_type))
        if op in ("eq", "neq") and array_type is not None:  # REQ-2398: an array's = and <>
            parts.append(_array_equality(column, op, val, collector, array_type))
        elif op in ("eq", "neq") and is_json_type(data_type):
            # A jsonb column's equality (type_map.JSONBFilter, Hasura's _eq and _neq): of the
            # JSON value as jsonb, which compares documents, not their text.
            value = exp.cast(
                literal_expr(_json.dumps(val, separators=(",", ":"))),
                exp.DataType.build("JSONB", dialect="postgres"),
            )
            parts.append(_COMPARISONS[op](this=column.copy(), expression=value))
        elif op in _COMPARISONS:
            rhs = _comparison_value(val, collector, cast_type, read, data_type is not None)
            parts.append(_COMPARISONS[op](this=column.copy(), expression=rhs))
        elif op in ("in", "nin") and not val:
            # REQ-2398: of no value, IN keeps no row and NOT IN every row, a null column's too
            # (Hasura's c = ANY('{}')); IN () is no engine's SQL.
            parts.append(exp.Boolean(this=op == "nin"))
        elif op == "in":
            values = [
                v
                if isinstance(v, exp.Expr)
                else param(collector, v, read)
                if cast_type is None or not isinstance(v, str)
                else _comparison_value(v, collector, cast_type, read)
                for v in val
            ]
            parts.append(exp.In(this=column.copy(), expressions=values))
        elif op == "nin":  # REQ-2398
            (in_list,) = _compile_column_filter(column, {"in": val}, collector, data_type)
            parts.append(exp.Not(this=exp.Paren(this=in_list)))
        elif op in ("like", "nlike"):
            like = exp.Like(this=column.copy(), expression=param(collector, val))
            parts.append(like if op == "like" else exp.Not(this=like))
        elif op in ("ilike", "nilike"):  # REQ-2136: LIKE with case ignored, in every engine's SQL
            ilike = exp.Like(
                this=exp.Lower(this=column.copy()),
                expression=exp.Lower(this=param(collector, val)),
            )
            parts.append(ilike if op == "ilike" else exp.Not(this=ilike))
        elif op in _PATTERN_MATCHES:  # REQ-2398
            node, negated = _PATTERN_MATCHES[op]
            pattern = str(val)
            if op in ("similar", "nsimilar"):
                # PostgreSQL's own reading of SIMILAR TO: ~ of the ARE it writes of the pattern
                # (similar_escape_internal), so every engine matches it by its regex form.
                pattern = _similar_are(op, pattern)
            # The pattern is a literal: each engine's form of a PostgreSQL pattern is translated
            # from its text when the statement is written (transpiler.polyfill.regex).
            matched = node(this=column.copy(), expression=literal_expr(pattern))
            parts.append(exp.Not(this=matched) if negated else matched)
        elif op in ("contains", "contained_in"):  # REQ-2398: @> and <@
            parts.append(_containment(column, op, val, collector, data_type, array_type))
        elif op in _KEY_TESTS:  # REQ-2398: jsonb's ?, ?| and ?&
            _require_jsonb(column, op, data_type)
            keys: exp.Expr = (
                literal_expr(str(val))
                if op == "has_key"
                else exp.cast(
                    exp.Array(expressions=[literal_expr(str(k)) for k in val]),
                    exp.DataType.build("TEXT[]", dialect="postgres"),
                )
            )
            parts.append(_KEY_TESTS[op](this=column.copy(), expression=keys))
        elif op == "is_null":
            parts.append(exp.Is(this=column.copy(), expression=exp.Null(), negate=not val))
        else:
            # A condition this compiler does not know (a relationship's, where none is taken) is
            # refused: dropping it would read wider than asked.
            raise ValueError(f"unsupported condition {op!r} on {column.sql(dialect='postgres')}")
    return parts


def junction_hop(  # REQ-1586
    join_meta: JoinMeta,
    source_alias: str,
    target_alias: str,
    use_catalog: bool,
    sources: StatementSources,
) -> Hop | None:
    """``join_meta``'s two hops through its junction, the junction added to ``sources`` (so it
    is governed and routed as every table the statement reads); None for a relationship with no
    junction. The junction is read under ``<target_alias>_via``. Its keys pair positionally with
    the relationship's own (``key_list``); keys of unequal length are a malformed declaration and
    are refused."""
    via = join_meta.via
    if via is None:
        return None
    sources.add_table(via.table)
    via_alias = f"{target_alias}_via"
    # REQ-1586: each pair cast as a foreign-key join's columns are (join_equality), where its two
    # types are not implicitly coercible: a keyed entity's integer key against its link row's text.
    to_target = [
        join_equality(col(v, via_alias), via_type, col(t, target_alias), key_type)
        for v, t, (via_type, key_type) in zip(
            via.target_columns,
            key_list(join_meta.target_column),
            via.target_types,
            strict=True,
        )
    ]
    type_filter = None
    if via.type_column:
        if via.type_value is None:
            raise ValueError(
                f"junction {via.table.table_name!r} has type column {via.type_column!r} "
                "but the relationship names no type value"
            )
        type_filter = exp.EQ(
            this=col(via.type_column, via_alias), expression=str_value(via.type_value)
        )
    # Each pair's two sides, cast as join_equality casts them, so the grouped read keyed by the
    # junction's side joins back to the source's side as the hop itself joined them.
    source_keys = tuple(
        (
            join_operand(col(v, via_alias), via_type, key_type),
            join_operand(col(s, source_alias), key_type, via_type),
        )
        for v, s, (via_type, key_type) in zip(
            via.source_columns,
            key_list(join_meta.source_column),
            via.source_types,
            strict=True,
        )
    )
    to_source = [exp.EQ(this=v.copy(), expression=s.copy()) for v, s in source_keys]
    return Hop(
        via=table_node(via.table, use_catalog, via_alias),
        to_target=all_of(to_target),
        to_source=all_of(to_source),
        joined=exp.Is(
            this=col(key_list(join_meta.target_column)[0], target_alias),
            expression=exp.Null(),
            negate=True,
        ),
        source_keys=source_keys,
        type_filter=type_filter,
    )


class RelationshipConditions:  # REQ-2136
    """A where's relationship conditions, for a where over ``type_name``'s rows read as
    ``alias``: each a row with a related row matching its own where, compiled to the row's key IN
    the keys of the relationship's target rows matching it (EXISTS through a junction). Every
    target read is added to the statement's ``sources``, and the subquery is governed as the rest
    of the statement is (stage2._govern_selects)."""

    def __init__(
        self,
        ctx: CompilationContext,
        type_name: str,
        use_catalog: bool,
        sources: StatementSources,
        counter: list[int] | None = None,
    ) -> None:
        self.ctx = ctx
        self.type_name = type_name
        self.use_catalog = use_catalog
        self.sources = sources
        # Shared by every level, so each EXISTS reads its target under its own alias.
        self.counter = counter if counter is not None else [0]

    def join(self, field: str) -> JoinMeta | None:
        return self.ctx.joins.get((self.type_name, field))

    def exists(
        self,
        join_meta: JoinMeta,
        where: dict,
        collector: ParamCollector,
        alias: str,
        table_id: int,
    ) -> exp.Expr:
        self.counter[0] += 1
        inner = f"w{self.counter[0]}"
        target = join_meta.target
        self.sources.add_table(target)
        src, tgt = join_sides(join_meta, alias, inner, self.ctx, table_id)
        deeper = RelationshipConditions(
            self.ctx, target.type_name, self.use_catalog, self.sources, self.counter
        )
        cond = _where_parts(
            where,
            collector,
            inner,
            self.ctx.virtual_columns.get(target.table_id),
            target.table_id,
            self.ctx.exposed_to_physical,
            deeper,
            self.ctx.aggregate_columns,
            self.ctx.array_columns,
            self.ctx.postgraphile_tables,
            self.ctx.where_values,
        )
        target_from = table_node(target, self.use_catalog, inner)
        # REQ-1586: a junction-backed relationship's related rows are those its junction names.
        hop = junction_hop(join_meta, alias, inner, self.use_catalog, self.sources)
        if hop is not None:
            related = exp.Select(
                expressions=[exp.Literal.number(1)],
                from_=exp.From(this=target_from),
                joins=hop.from_joins(),
                where=exp.Where(
                    this=exp.And(this=hop.to_source.copy(), expression=exp.Paren(this=all_of(cond)))
                ),
            )
            return exp.Exists(this=related)
        # The related rows' keys, not a correlated EXISTS: uncorrelated, PostgreSQL plans the
        # subquery once and hashes it. A correlated EXISTS it plans twice (as EXISTS and as the
        # hashed IN it may become), and each nested condition twice within each, so the ontology
        # view's reach filter (REQ-2174), nested a hop per level, took most of a second to plan at
        # four hops. The same truth as EXISTS: the null keys are left out (an equality never
        # matches them) and a null source key is FALSE (COALESCE), so NOT keeps the row as NOT
        # EXISTS does. ``cond`` is its conditions ANDed (_compile_where), so it needs no parens --
        # each level of nesting is a level of the parser's recursion too.
        keys = exp.Select(
            expressions=[tgt.copy()],
            from_=exp.From(this=target_from),
            where=exp.Where(
                this=all_of([exp.Is(this=tgt, expression=exp.Null(), negate=True), *cond])
            ),
        )
        return exp.Coalesce(
            this=exp.In(this=src, query=exp.Subquery(this=keys)),
            expressions=[exp.Boolean(this=False)],
        )


#: The operators of an enum's or a money's filter that take its values.
_VALUE_OPERATORS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in", "nin"})


def _enum_label(
    value: object,  # object-ok: a where value as the request gave it
    labels: Mapping[str, str],
    column: str,
) -> object:  # object-ok: the label, or the value refused
    """The label of an enum column's ``value`` (REQ-221). A GraphQL request writes a value by its
    enum value's name (``SAD``), which stands for its label (``sad``); the REST surface hands its
    filter over already coerced (``_query_helpers.request_variables``), as the label itself. Any
    other value names no label of the enum and is refused."""
    if isinstance(value, str):
        if value in labels:
            return labels[value]
        if value in labels.values():
            return str(value)  # read here, though bound: another value may be none of the labels
    raise ValueError(f"{value!r} is no value of the enum of column {column!r}")


def _money_amount(
    value: object,  # object-ok: a where value as the request gave it
    column: str,
) -> exp.Expr:
    """A money column's where value, its amount (REQ-2171), as money's input of its digits: a
    money compares with money only (PostgreSQL has no money = double precision), and money's
    input reads the digits as numeric's cast to money rounds them, on every dialect
    (transpiler.pg_money)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{value!r} is no amount of the money column {column!r}")
    digits = format(Decimal(repr(value)), "f") if isinstance(value, float) else str(value)
    return exp.Cast(this=literal_expr(digits), to=exp.DataType.build("MONEY", dialect="postgres"))


def _valued(filter_obj: dict, form: WhereValues, column: str) -> dict:
    """A column's filter with each of its values as ``form`` says the column's value is named:
    an enum's label (:func:`_enum_label`), a money's amount as money (:func:`_money_amount`)."""
    labels = form.labels
    out = dict(filter_obj)
    for name, val in filter_obj.items():
        if compiled_operator(name) not in _VALUE_OPERATORS or val is None:
            continue
        one = (
            (lambda v, labels=labels: _enum_label(v, labels, column))
            if labels is not None
            else (lambda v: _money_amount(v, column))
        )
        out[name] = [one(v) for v in val] if isinstance(val, list) else one(val)
    return out


def _where_parts(
    where_obj: dict,
    collector: ParamCollector,
    alias: str | None,
    virtual_vals: dict[str, str] | None = None,
    table_id: int | None = None,
    exposed_to_physical: dict | None = None,
    relationships: RelationshipConditions | None = None,
    column_types: dict[int, list[tuple[str, str]]] | None = None,
    array_types: dict[int, dict[str, str]] | None = None,
    postgraphile_tables: frozenset[int] = frozenset(),
    where_values: dict[int, dict[str, WhereValues]] | None = None,
) -> list[exp.Expr]:
    """The conditions of a where input object, each one conjunct (TRUE alone for none): what
    :func:`_compile_where` ANDs. A relationship's condition is compiled only where
    ``relationships`` is given (a root field's where, its rows aliased); elsewhere it is refused,
    never dropped. ``column_types`` is the context's ``aggregate_columns``: each table's columns
    with their registered types, by which a text value compared with a typed column is cast to
    its type. ``array_types`` is the context's ``array_columns``: each table's typed array columns
    with their IR array types, to which a list compared with one is cast (REQ-2398).
    ``postgraphile_tables`` is the context's: the tables whose filter combines by PostGraphile's
    ``and`` / ``or`` / ``not`` (REQ-2398)."""
    parts: list[exp.Expr] = []
    _e2p = exposed_to_physical or {}
    _types = dict(column_types.get(table_id, [])) if column_types and table_id is not None else {}
    _arrays = array_types.get(table_id, {}) if array_types and table_id is not None else {}
    _forms = where_values.get(table_id, {}) if where_values and table_id is not None else {}

    def nested(sub: dict) -> list[exp.Expr]:
        return _where_parts(
            sub,
            collector,
            alias,
            virtual_vals,
            table_id,
            exposed_to_physical,
            relationships,
            column_types,
            array_types,
            postgraphile_tables,
            where_values,
        )

    combines_by_name = table_id in postgraphile_tables
    for key, value in where_obj.items():
        if isinstance(key, InClear):
            assert table_id is not None  # a root field's where, of a registered table
            parts.append(in_clear(col(_e2p.get((table_id, key.field), key.field), alias)))
            continue
        if combines_by_name:
            key = compiled_logical(key)  # REQ-2398: PostGraphile's and is _and
        if key in ("_and", "_or"):
            value = _as_list(value)
        if key == "_and":
            conjuncts = [part for sub in value for part in nested(sub)]
            # None to hold: every row (REQ-2136, a where built from a view's state can be empty).
            parts.append(exp.Paren(this=all_of(conjuncts)) if conjuncts else exp.Boolean(this=True))
            continue
        if key == "_or":
            alternatives = [all_of(nested(sub)) for sub in value]
            if not alternatives:
                # None of which to hold: no row.
                parts.append(exp.Boolean(this=False))
                continue
            either = alternatives[0]
            for alternative in alternatives[1:]:
                either = exp.Or(this=either, expression=alternative)
            parts.append(exp.Paren(this=either))
            continue

        if key == "_not":
            # Plain SQL NOT, as Hasura's: a comparison with a null stays null and keeps no row.
            parts.append(exp.Not(this=exp.Paren(this=all_of(nested(value)))))
            continue

        join_meta = relationships.join(key) if relationships is not None else None
        if relationships is not None and join_meta is not None:
            if alias is None or table_id is None:
                raise ValueError(f"relationship condition {key!r} needs its rows aliased")
            parts.append(relationships.exists(join_meta, value, collector, alias, table_id))
            continue

        # Virtual column: resolve at compile time — no physical column exists
        if key in _VIRTUAL_COLS and virtual_vals is not None:
            vv = virtual_vals.get(key, "")
            parts.extend(_compile_virtual_col_filter(vv, value))
            continue

        # Column filter: map GQL name → physical name, quoted as a column of the rows' alias
        phys_key = _e2p.get((table_id, key), key) if table_id is not None else key
        form = _forms.get(phys_key)
        if form is not None and form.native_array is not None:
            parts.extend(
                _native_array_filter(col(phys_key, alias), value, collector, form.native_array, key)
            )
            continue
        if form is not None:
            value = _valued(value, form, key)
        parts.extend(
            _compile_column_filter(
                col(phys_key, alias), value, collector, _types.get(phys_key), _arrays.get(phys_key)
            )
        )

    return parts or [exp.Boolean(this=True)]


def _compile_where(
    where_obj: dict,
    collector: ParamCollector,
    alias: str | None,
    virtual_vals: dict[str, str] | None = None,
    table_id: int | None = None,
    exposed_to_physical: dict | None = None,
    relationships: RelationshipConditions | None = None,
    column_types: dict[int, list[tuple[str, str]]] | None = None,
    array_types: dict[int, dict[str, str]] | None = None,
    postgraphile_tables: frozenset[int] = frozenset(),
    where_values: dict[int, dict[str, WhereValues]] | None = None,
) -> exp.Expr:  # REQ-913
    """Compile a where input object to one condition: its conjuncts (:func:`_where_parts`) ANDed
    as the reader nests them, TRUE for none."""
    return all_of(
        _where_parts(
            where_obj,
            collector,
            alias,
            virtual_vals,
            table_id,
            exposed_to_physical,
            relationships,
            column_types,
            array_types,
            postgraphile_tables,
            where_values,
        )
    )


# --- ORDER BY compilation ---


_DIRECTION_SQL = {
    "asc": "ASC",
    "desc": "DESC",
    "asc_nulls_first": "ASC NULLS FIRST",
    "asc_nulls_last": "ASC NULLS LAST",
    "desc_nulls_first": "DESC NULLS FIRST",
    "desc_nulls_last": "DESC NULLS LAST",
}


#: Each direction's reverse, NULLS placement included: a backward page reads its rows this way.
_REVERSED_DIRECTION = {
    "asc": "desc",
    "desc": "asc",
    "asc_nulls_first": "desc_nulls_last",
    "asc_nulls_last": "desc_nulls_first",
    "desc_nulls_first": "asc_nulls_last",
    "desc_nulls_last": "asc_nulls_first",
}


#: Each direction as an ordered term holds it: (descending, nulls first), as the reader reads
#: the written direction (ASC NULLS LAST is ASC; DESC NULLS FIRST is DESC).
_ORDERED: dict[str, tuple[bool, bool]] = {
    "asc": (False, False),
    "desc": (True, True),
    "asc_nulls_first": (False, True),
    "asc_nulls_last": (False, False),
    "desc_nulls_first": (True, True),
    "desc_nulls_last": (True, False),
}


def _order_items(  # REQ-913
    order_by_list: list[dict],
    alias: str | None,
    table_id: int | None = None,
    exposed_to_physical: dict | None = None,
    reverse: bool = False,
    related: Callable[[str, dict], list[exp.Ordered]] | None = None,
) -> list[exp.Ordered]:
    """Compile an order_by input list to its ORDER BY terms.

    Hasura v2 format: each item is {column_name: direction} where direction
    is one of: asc, desc, asc_nulls_first, asc_nulls_last, desc_nulls_first,
    desc_nulls_last. ``reverse`` takes each direction's reverse (REQ-218: a backward page).
    ``related`` gives the terms of an entry ordering by a related object's fields, ``{relationship:
    {column: direction}}`` (REQ-202); a list read with no such joins refuses the entry.
    """
    items: list[exp.Ordered] = []
    _e2p = exposed_to_physical or {}

    def ordered(column: exp.Column, given: str) -> exp.Ordered:
        direction = compiled_order_direction(given)  # REQ-194: graphql-default's DESC is desc
        if reverse:
            direction = _REVERSED_DIRECTION.get(direction, direction)
        held = _ORDERED.get(direction)
        if held is None:
            raise ValueError(f"Unknown order direction: {given!r}")
        desc, nulls_first = held
        return exp.Ordered(this=column, desc=desc, nulls_first=nulls_first)

    for item in order_by_list:
        for col_name, direction in item.items():
            if isinstance(direction, dict):
                if related is None:
                    raise ValueError(f"order_by cannot order these rows by {col_name!r}'s fields")
                items += related(col_name, direction)
                continue
            phys_col = (
                _e2p.get((table_id, col_name), col_name) if table_id is not None else col_name
            )
            items.append(ordered(col(phys_col, alias), direction))
    return items


def order_names_relationship(order_by: object) -> bool:  # object-ok: an order_by argument's value
    """Whether ``order_by`` orders by a related object's fields (REQ-202), which reads the
    field's rows under an alias."""
    items = order_by if isinstance(order_by, list) else [order_by]
    return any(isinstance(i, dict) and any(isinstance(v, dict) for v in i.values()) for i in items)


def where_names_relationship(  # REQ-2136
    where: object,  # object-ok: truly-any payload — a where argument value of any shape, checked by isinstance inside
    ctx: CompilationContext,
    type_name: str,
) -> bool:
    """Whether ``where`` (a where argument's value) states a relationship's condition, which
    reads the field's rows under an alias. A combinator is looked into under Provisa's name or
    PostGraphile's (REQ-2398); a column named as one is looked into too, finding no relationship
    in its comparison."""
    if isinstance(where, list):
        return any(where_names_relationship(w, ctx, type_name) for w in where)
    if not isinstance(where, dict):
        return False
    return any(
        (
            compiled_logical(k) in ("_and", "_or", "_not")
            and where_names_relationship(v, ctx, type_name)
        )
        or (type_name, k) in ctx.joins
        for k, v in where.items()
    )


def _has_joins(field_node: FieldNode, ctx: CompilationContext, type_name: str) -> bool:
    """Check if any selected field is a relationship (requires JOIN)."""
    if not field_node.selection_set:
        return False
    for sel in field_node.selection_set.selections:
        if isinstance(sel, FieldNode):
            if (type_name, sel.name.value) in ctx.joins:
                return True
    return False


# Args a LATERAL join applies when a relationship field is joined row by row.
_LATERAL_FORCE_ARGS = frozenset({"where", "order_by", "offset", "distinct_on"})


def _has_lateral_force_args(field_node: FieldNode) -> bool:
    return any(arg.name.value in _LATERAL_FORCE_ARGS for arg in field_node.arguments)


def _joins_row_level_to_one(
    field_node: FieldNode, join_meta: JoinMeta, ctx: CompilationContext
) -> bool:
    """Whether the to-one field ``field_node`` reads, itself or down a chain of to-one fields, a
    table replicated row by row. REQ-1915 binds such a table as the target of a JOIN, and key
    pushdown fetches its rows only there, so the field is joined, not aggregated. A to-many field
    keeps its list aggregate, and the statement is refused."""
    if join_meta.cardinality == "one-to-many":
        return False
    target = join_meta.target
    if target.table_id in ctx.row_level_tables:
        return True
    if not field_node.selection_set:
        return False
    for sel in field_node.selection_set.selections:
        if isinstance(sel, FieldNode):
            below = ctx.joins.get((target.type_name, sel.name.value))
            if below is not None and _joins_row_level_to_one(sel, below, ctx):
                return True
    return False


@dataclass(frozen=True)
class NonNegativeInt:
    """How a nested field's ``name`` argument (its limit, its offset) is read (``ValueRead``)."""

    name: str

    def __call__(self, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{self.name} must be an integer")
        if value < 0:
            raise ValueError(f"{self.name} must be non-negative")
        return int(value)


def field_arg(field_node: FieldNode, name: str, variables: dict | None) -> Any:  # noqa: ANN401 -- any value
    """The value of ``field_node``'s argument ``name``."""
    for arg in field_node.arguments or ():
        if arg.name.value == name:
            return _extract_value(arg.value, variables)
    return None


def _field_args(field_node: FieldNode, variables: dict | None) -> dict:
    return {arg.name.value: _extract_value(arg.value, variables) for arg in field_node.arguments}
