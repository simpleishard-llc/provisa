# Copyright (c) 2026 Kenneth Stott
# Canary: 410fc6ab-8a63-4b9b-98c9-b11ef1ed3ee9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's functions on DuckDB where the arguments, not a name, choose the rewrite (REQ-2167,
PGWIRE'S CATALOG FUNCTIONS); a rewrite of a name is a row of provisa.transpiler.function_macros.

``before`` reads the PostgreSQL statement, ahead of sqlglot's transpile, for the calls that
transpile drops arguments of or sends to a DuckDB function of the same name and another meaning:
``random(min, max)``, ``regexp_matches``, ``substring(text FROM pattern)``, ``btrim`` of a bytea,
and so on. ``after`` writes, on
the DuckDB statement, what PostgreSQL's parser would not keep (it reads ``->`` as a JSON operator,
a third REGEXP_EXTRACT argument as a position, and DATE_PART as EXTRACT): those calls cross the transpile as a
placeholder function."""

# Requirements: REQ-2167

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlglot
import sqlglot.expressions as exp
from provisa.transpiler.node_names import pg_type_name
from sqlglot.dialects.postgres import Postgres
from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from provisa.transpiler import function_macros, pg_syntax, pg_xml
from provisa.transpiler.form_templates import decimal, fill, raised
from provisa.transpiler.pg_forms_types import REFUSED
from provisa.transpiler.pg_literals import postgres_literals, postgres_literals_tree, text_literal

_REGEXP_MATCHES = "provisa_regexp_matches"
_ENCODE_ESCAPE = "provisa_encode_escape"
_DECODE_ESCAPE = "provisa_decode_escape"
_REGEXP_GROUP = "provisa_regexp_group"
_DATE_PART = "provisa_date_part"

#: A function named for a type: a cast to it.
_TYPE_CALLS = {
    "numeric": "text",  # a numeric's digits, exact: pgwire sends them as the numeric declared
    "text": "text",
    "name": "text",
    "varchar": "varchar",
    "bool": "boolean",
    "oid": "oid",
    "regclass": "regclass",
}
#: A length-carrying cast function: (value, typmod, is_explicit); a typmod counts the header.
_SIZED_CALLS = {"varchar": "varchar", "bpchar": "bpchar"}
#: Calls an overload of whose DuckDB's function of the name does not take, or sqlglot cannot write:
#: (name, argument count) -> the UDF that answers it.
_UDF_CALLS = {
    ("like_escape", 2): "PROVISA_LIKE_ESCAPE",
    ("normalize", 2): "PROVISA_NORMALIZE",
    ("regexp_split_to_array", 3): "PROVISA_REGEXP_SPLIT",
}

#: How a row reads its argument, by the type that opens the row's name.
_SPELLED = {
    "numeric": lambda node: _numeric_digits(node),
    "jsonb": lambda node: _jsonb_digits(node),
}

#: The numeric rows whose form is the engine's own function of a DECIMAL: a literal reaches them
#: as the sized DECIMAL postgres_literals casts it to, never as its digits' text, which DuckDB's
#: ceil and its kin cannot choose an overload for.
_OF_A_DECIMAL = frozenset(f"numeric_{name}" for name in ("ceil", "floor", "round", "trunc"))

#: The send functions of the object identifier types whose names the engine has no catalog to
#: look up (regclass, regtype, regnamespace and regrole are the catalog's): the oid a name stands
#: for is unknown, so a call of one on a name is refused by name, as its output function is.
_NAMED_OBJECT_SENDS = frozenset(
    f"{reg}send"
    for reg in (
        "regproc",
        "regprocedure",
        "regoper",
        "regoperator",
        "regconfig",
        "regdictionary",
        "regcollation",
    )
)

#: The statements ``before`` has anything to do in.
_NAMED = re.compile(
    r"\b(random|regexp_matches|timezone|to_timestamp|[blr]?trim|setseed"
    r"|overlay|substring|extract|date_part|decode|encode|pg_size_pretty|current_schemas)\b",
    re.IGNORECASE,
)
#: The statements ``typed_calls`` has anything to do in.
_CALLED = re.compile(
    r"\b("
    + "|".join(
        sorted(
            {
                *_TYPE_CALLS,
                *_SIZED_CALLS,
                *(n for n, _ in _UDF_CALLS),
                *(n for n, _, _ in function_macros.OVERLOADS),
                # overlaps as a statement written again through sqlglot names it: its routine.
                pg_syntax.OVERLAPS,
                *_NAMED_OBJECT_SENDS,
                "generate_subscripts",
                "to_date",
                "to_timestamp",
            }
        )
    )
    + r"|bit_count|get_bit|set_bit|substr|substring|overlay|gcd|lcm|factorial|generate_series"
    r"|isfinite|date_add|timezone|length|string_agg|position|sum|char|chr|bit|xid|age|like|format"
    r"|notlike|like_escape|convert|json_object|unnest|trunc|pg_get_object_address"
    r"|regexp_split_to_table|strpos|pg_typeof|make_interval|overlaps|random_normal|trim_scale"
    r"|min_scale|int2vectorsend)\"?\s*\(",
    re.IGNORECASE,
)

#: A cast's type that DuckDB holds as another, so its typeof cannot say it.
_HELD_AS_ANOTHER = {
    exp.DataType.Type.JSONB: "jsonb",
    exp.DataType.Type.VARCHAR: "character varying",
    exp.DataType.Type.CHAR: "character",
    exp.DataType.Type.BPCHAR: "character",
    exp.DataType.Type.NAME: "name",
}

#: make_interval's parameters, and what one not given is.
_MAKE_INTERVAL = ("years", "months", "weeks", "days", "hours", "mins", "secs")
_NO_INTERVAL = ("0", "0", "0", "0", "0", "0", "0.0")

_RANDOM_BOUNDS = "lower bound must be less than or equal to upper bound"


#: The names PostgreSQL reads a part of a second as (datetktbl).
_SECOND_PARTS = frozenset({"s", "sec", "secs", "second", "seconds"})


#: The units PostgreSQL answers of an infinite date or timestamp as an infinity of its sign
#: (NonFiniteTimestampTzPart), in each spelling it reads; it answers NULL of any other unit.
_INFINITE_UNITS = (
    "y", "yr", "yrs", "year", "years", "dec", "decade", "decades", "decs", "c", "cent",
    "centuries", "century", "mil", "millennia", "millennium", "millenniums", "mils", "j", "jd",
    "julian", "isoyear", "epoch",
)  # fmt: skip


def _date_part(part: exp.Expr, value: exp.Expr) -> exp.Expr:
    """date_part of a unit and a value: DuckDB's, which answers NULL of an infinite date or
    timestamp (and of no finite value), guarded with PostgreSQL's answer there (REQ-2236). An
    infinity's text is "infinity" or "-infinity", so its sign is read of it whatever its type."""
    return fill(
        "CASE WHEN __part IS NOT NULL AND __value IS NOT NULL AND __own IS NULL THEN "
        "CASE WHEN LOWER(__part) IN (__units) THEN CASE WHEN CAST(__value AS TEXT) LIKE '-%' "
        "THEN CAST('-Infinity' AS DOUBLE PRECISION) ELSE CAST('Infinity' AS DOUBLE PRECISION) END "
        "END ELSE __own END",
        part=part,
        value=value,
        own=fill("provisa_date_part(__part, __value)", part=part, value=value),
        units=[exp.Literal.string(unit) for unit in _INFINITE_UNITS],
    )


def _of_a_second(node: exp.Extract) -> bool:
    """Whether ``node`` reads a second (of a value that has one: PostgreSQL refuses a date's)."""
    part = node.this.this if isinstance(node.this, exp.Cast) else node.this
    named = part.name if isinstance(part, exp.Var) else part.this if part.is_string else None
    if not isinstance(named, str) or named.strip().lower() not in _SECOND_PARTS:
        return False
    value = node.expression
    return not (isinstance(value, exp.Cast) and value.to.is_type("date"))


def _is_null(node: exp.Expr) -> bool:
    return isinstance(node, exp.Null) or (isinstance(node, exp.Cast) and _is_null(node.this))


def _cast_to(node: exp.Expr, *kinds: Any) -> bool:
    return isinstance(node, exp.Cast) and node.to.this in kinds


def _character_literal(node: exp.Expr) -> bool:
    """A text literal cast to character(n)."""
    return (
        _cast_to(node, exp.DataType.Type.CHAR)
        and isinstance(node.this, exp.Literal)
        and node.this.is_string
    )


def _held_character(node: exp.Expr) -> exp.Expr:
    """A text literal cast to character(n) as PostgreSQL holds it: its first n characters padded
    with spaces to n, n 1 where none is said. DuckDB holds the cast as the text. Any other value
    is as it stands."""
    if not isinstance(node, exp.Cast) or not _character_literal(node):
        return node
    params = node.to.expressions
    length = int(params[0].this.this) if params else 1
    return exp.Literal.string(node.this.this[:length].ljust(length))


def _is_bytea(node: exp.Expr) -> bool:
    if isinstance(node, (exp.Unhex, exp.Decode)):
        return True  # a bytea literal, as postgres_literals writes it
    if isinstance(node, exp.Anonymous):
        return node.name.lower() == "unhex"
    return _cast_to(node, exp.DataType.Type.VARBINARY)


def _is_text(node: exp.Expr) -> bool:
    if isinstance(node, exp.Literal):
        return node.is_string
    return isinstance(node, exp.DPipe) or _cast_to(
        node, exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR
    )


def capture_groups(pattern: str) -> int:
    """How many capturing groups a regular expression has: each ``(`` not escaped, not in a
    bracket expression and not opening a ``(?`` group."""
    count = 0
    position = 0
    in_bracket = False
    while position < len(pattern):
        char = pattern[position]
        if char == "\\":
            position += 2
            continue
        if in_bracket:
            in_bracket = char != "]"
        elif char == "[":
            in_bracket = True
            if pattern[position + 1 : position + 2] == "]":
                position += 1  # a ] first in a bracket expression is a member of it
        elif char == "(" and pattern[position + 1 : position + 2] != "?":
            count += 1
        position += 1
    return count


def _scale(node: exp.Expr) -> int | None:
    """The scale a numeric bound says; None where the statement does not say it."""
    if isinstance(node, exp.Literal) and not node.is_string and "." in node.this:
        return len(node.this.partition(".")[2])
    return None


def _said_scale(node: exp.Expr) -> int | None:
    """A numeric bound's scale (its dscale) where the statement says it: a literal's digits after
    the point, a whole number's none, a numeric cast's typmod scale; None where the engine alone
    knows it (a column)."""
    if isinstance(node, (exp.Paren, exp.Neg)):
        return _said_scale(node.this)
    if isinstance(node, exp.Literal) and not node.is_string:
        if node.is_int:
            return 0
        written = node.this.lower()
        return None if "e" in written else len(written.partition(".")[2])
    if _cast_to(node, exp.DataType.Type.INT, exp.DataType.Type.SMALLINT, exp.DataType.Type.BIGINT):
        return 0
    if isinstance(node, exp.Cast) and _cast_to(node, exp.DataType.Type.DECIMAL):
        typmod = node.to.expressions
        if not typmod:
            return _said_scale(node.this)
        return int(typmod[1].this.name) if len(typmod) > 1 else 0
    return None


def _numeric_draw(low: exp.Expr, high: exp.Expr, scale: int) -> exp.Expr:
    """numeric_random's draw: a whole number of steps of ``scale`` from ``low``, uniform over the
    steps up to ``high``, both bounds among them, as a numeric of that scale."""
    unit = exp.cast(
        exp.Literal.number(f"0.{'0' * (scale - 1)}1" if scale else "1"),
        decimal(38, scale),
    )
    tens = exp.cast(exp.Literal.number(10**scale), exp.DataType.build("DECIMAL(38, 0)"))
    steps = exp.cast((high.copy() - low.copy()) * tens, exp.DataType.build("BIGINT"))
    step = exp.cast(
        exp.Floor(this=exp.Rand() * (steps + exp.Literal.number(1))),
        exp.DataType.build("DECIMAL(38, 0)"),
    )
    return exp.cast(low.copy() + step * unit, decimal(38, scale))


def _random(low: exp.Expr, high: exp.Expr) -> exp.Expr:
    """random(min, max): an integer of the bounds' type, or a numeric of the larger scale of the
    two, uniform between them, refused as PostgreSQL refuses inverted bounds."""
    type_ = exp.DataType.Type
    nodes = (low, high)
    whole = low.copy() + exp.Floor(
        this=exp.Rand() * (high.copy() - low.copy() + exp.Literal.number(1))
    )
    between = low.copy() + (high.copy() - low.copy()) * exp.Rand()
    said = [_said_scale(n) for n in nodes]
    drawn: exp.Expr
    if any(_cast_to(n, type_.BIGINT) for n in nodes):
        drawn = exp.cast(whole, exp.DataType.build("BIGINT"))
    elif all(
        _cast_to(n, type_.INT, type_.SMALLINT) or (isinstance(n, exp.Literal) and n.is_int)
        for n in nodes
    ):
        drawn = exp.cast(whole, exp.DataType.build("INT"))
    elif any(_cast_to(n, type_.DECIMAL) or _scale(n) is not None for n in nodes):
        if None not in said:
            drawn = _numeric_draw(low, high, max(s for s in said if s is not None))
        else:
            scales = [s for s in map(_scale, nodes) if s is not None]
            drawn = (
                exp.Round(this=between, decimals=exp.Literal.number(max(scales)))
                if scales
                else between
            )
    else:
        # The statement does not say the bounds' type: the engine knows it when it binds.
        drawn = exp.Case(
            ifs=[
                exp.If(
                    this=exp.Like(
                        this=exp.Anonymous(this="TYPEOF", expressions=[low.copy()]),
                        expression=exp.Literal.string("DECIMAL%"),
                    ),
                    true=between,
                )
            ],
            default=whole,
        )
    refused = exp.Anonymous(this="ERROR", expressions=[exp.Literal.string(_RANDOM_BOUNDS)])
    return exp.Case(
        ifs=[exp.If(this=exp.GT(this=low.copy(), expression=high.copy()), true=refused)],
        default=drawn,
    )


def _hex_trimmed(value: exp.Expr, chars: exp.Expr, leading: bool, trailing: bool) -> exp.Expr:
    """btrim, ltrim or rtrim of a bytea: DuckDB trims only text, so its hex is trimmed, pair by
    pair. Each alternative is two digits and the leading pattern is anchored at the start and the
    trailing one at the (even) end, so a match always falls on a byte."""
    bytes_ = fill("ARRAY_TO_STRING(REGEXP_EXTRACT_ALL(HEX(__chars), '..'), '|')", chars=chars)
    out = fill("HEX(__value)", value=value)
    if leading:
        out = fill("REGEXP_REPLACE(__out, '^(?:' || __bytes || ')*', '')", out=out, bytes=bytes_)
    if trailing:
        out = fill("REGEXP_REPLACE(__out, '(?:' || __bytes || ')*$', '')", out=out, bytes=bytes_)
    return fill("UNHEX(__out)", out=out)


def _regex_substring(value: exp.Expr, pattern: exp.Expr) -> exp.Expr:
    """substring(string FROM pattern): the first group's text if the pattern has one, else the
    match's; NULL for no match. DuckDB chooses a group by a constant, so a pattern is a literal."""
    if _is_null(pattern):
        return fill("CAST(NULL AS TEXT)")
    literal = text_literal(pattern)
    if literal is None:
        raise NotImplementedError(
            "substring: a pattern that is not a literal is not supported; its group is chosen "
            "where the statement is read"
        )
    group = 1 if capture_groups(literal.this) else 0
    return fill(
        "CASE WHEN __value ~ __text THEN provisa_regexp_group(__value, __text, __group) END",
        value=value,
        text=literal,
        group=group,
    )


#: encode's and decode's forms, by the format the statement names.
_CODED = {
    ("encode", "hex"): "LOWER(HEX(__v))",
    ("encode", "base64"): "TO_BASE64(__v)",
    ("encode", "escape"): "provisa_encode_escape(__v)",
    ("decode", "hex"): "UNHEX(__v)",
    ("decode", "base64"): "FROM_BASE64(__v)",
    ("decode", "escape"): "provisa_decode_escape(__v)",
}


def _decoded(value: exp.Expr, fmt: exp.Expr, name: str) -> exp.Expr:
    """encode(bytea, format) and decode(text, format), by the format the statement names."""
    if _is_null(fmt):
        return fill("CAST(NULL AS TEXT)" if name == "encode" else "CAST(NULL AS BYTEA)")
    literal = text_literal(fmt)
    written = literal.this.lower() if literal is not None else None
    if written is None:
        raise NotImplementedError(
            f"{name}: a format that is not a literal is not supported; it is chosen where the "
            "statement is read"
        )
    if (name, written) not in _CODED:
        raise NotImplementedError(f"{name}: format {written} is not supported")
    return fill(_CODED[(name, written)], v=value)


def _rewrite(node: exp.Expr) -> exp.Expr:  # noqa: PLR0911, PLR0912 -- one branch per function
    def text(arg: exp.Expr) -> exp.Expr:
        return arg.transform(_rewrite)

    written: exp.Expr | None = None
    if isinstance(node, exp.CurrentSchemas):
        # The search path's schemas (pgwire's catalog: public), not DuckDB's.
        implicit = node.this.unnest()
        while isinstance(implicit, exp.Cast) and implicit.to.is_type(exp.DataType.Type.BOOLEAN):
            implicit = implicit.this.unnest()  # true::boolean says what true does
        if isinstance(implicit, exp.Boolean):
            written = fill("ARRAY['pg_catalog', 'public']" if implicit.this else "ARRAY['public']")
        elif isinstance(implicit, exp.Null):
            written = fill("CAST(NULL AS TEXT[])")  # strict: a NULL argument
        else:
            written = fill(
                "CASE WHEN __x THEN ARRAY['pg_catalog', 'public'] "
                "WHEN NOT __x THEN ARRAY['public'] END",
                x=text(node.this),
            )
    elif isinstance(node, exp.Rand) and node.args.get("lower") is not None:
        return _random(node.this.transform(_rewrite), node.args["lower"].transform(_rewrite))
    elif isinstance(node, exp.StrToTime):
        # PostgreSQL's to_timestamp says an instant, read in the session's time zone.
        node.set("this", node.this.transform(_rewrite))
        return exp.cast(node.copy(), "TIMESTAMPTZ")
    elif isinstance(node, exp.Trim) and _is_bytea(node.this):
        position = (node.args.get("position") or "").upper()
        written = _hex_trimmed(
            text(node.this),
            text(node.expression),
            position != "TRAILING",
            position != "LEADING",
        )
    elif isinstance(node, exp.Overlay) and not _is_bytea(node.this):
        value, placing, start = text(node.this), text(node.expression), text(node.args["from_"])
        length = node.args.get("for_")
        skip = text(length) if length is not None else fill("LENGTH(__p)", p=placing)
        written = fill(
            "CAST(SUBSTRING(__value, 1, __start - 1) || __placing || "
            "SUBSTRING(__value, __start + __skip) AS TEXT)",
            value=value,
            placing=placing,
            start=start,
            skip=skip,
        )
    elif (
        isinstance(node, exp.Substring)
        and node.args.get("length") is None
        and node.args.get("start") is not None
        and _is_text(node.args["start"])
    ):
        written = _regex_substring(text(node.this), node.args["start"])
    elif isinstance(node, exp.Extract) and _of_a_second(node):
        # DuckDB's second is a whole number: PostgreSQL's keeps its fraction, the second's
        # microseconds over a million, a numeric of scale 6 for EXTRACT and a float8 for
        # date_part (whose part is a text).
        micros = fill("provisa_date_part('microseconds', __v)", v=text(node.expression))
        exact = fill("(CAST(__m AS DECIMAL(20, 0)) * CAST(0.000001 AS DECIMAL(7, 6)))", m=micros)
        written = (
            exact
            if isinstance(node.this, exp.Var)
            else fill("CAST(__e AS DOUBLE PRECISION)", e=exact)
        )
    elif isinstance(node, exp.Extract) and not isinstance(node.this, exp.Var):
        written = _date_part(text(node.this), text(node.expression))
    elif isinstance(node, exp.Encode) and node.args.get("charset") is not None:
        written = _decoded(text(node.this), node.args["charset"], "encode")
    elif isinstance(node, exp.Decode) and node.args.get("charset") is not None:
        written = _decoded(text(node.this), node.args["charset"], "decode")
    elif isinstance(node, exp.Anonymous):
        name = node.name.lower()
        args = node.expressions
        if name == "timezone" and len(args) == 1:
            written = fill("TIMEZONE(CURRENT_SETTING('TimeZone'), __v)", v=text(args[0]))
        elif name == "regexp_matches":
            written = fill("provisa_regexp_matches(__args)", args=[text(a) for a in args])
        elif name == "setseed" and len(args) == 1:
            written = fill(
                "COALESCE(CAST(SETSEED(__s) AS TEXT), CASE WHEN __s IS NOT NULL THEN '' END)",
                s=text(args[0]),
            )
        elif name == "pg_size_pretty" and len(args) == 1:
            written = fill("PROVISA_SIZE_PRETTY(CAST(__v AS HUGEINT))", v=text(args[0]))
    return node if written is None else written


def _said_text(node: exp.Expr | None) -> bool:
    """Whether ``node`` is a string literal the statement casts to text."""
    return (
        isinstance(node, exp.Cast)
        and _cast_to(node, exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR)
        and isinstance(node.this, exp.Literal)
        and node.this.is_string
    )


def _names_an_object(node: exp.Expr) -> bool:
    """Whether ``node`` is a name cast to an object identifier type (``'now'::regproc``), not the
    digits of an oid, which its input function reads as that oid."""
    if not isinstance(node, exp.Cast):
        return False
    written = node.this.unnest()
    return isinstance(written, exp.Literal) and written.is_string and not written.this.isdigit()


def _is_interval(node: exp.Expr) -> bool:
    """Whether the statement says ``node`` is an interval: a cast to one, or a column of a VALUES
    list that casts it to one (function_macros.said_type)."""
    return (
        _cast_to(node, exp.DataType.Type.INTERVAL) or function_macros.said_type(node) == "interval"
    )


def _mixed_signs(step: exp.Expr) -> bool:
    """Whether ``step`` is an interval the statement writes whose months, days and time are not
    all of one sign (``'-1 year 2 days'``)."""
    from provisa.transpiler.pg_type_literals import interval_fields

    if not (_cast_to(step, exp.DataType.Type.INTERVAL) and isinstance(step.this, exp.Literal)):
        return False
    fields = interval_fields(step.this.this)
    return fields is not None and min(fields) < 0 < max(fields)


def _is_kind(node: exp.Expr, *names: str) -> bool:
    return isinstance(node, exp.Cast) and pg_type_name(node.to, sized=True) in names


_UNICODE_ESCAPE = re.compile(r"\\(\\|\+[0-9A-Fa-f]{6}|[0-9A-Fa-f]{4})")


def _unicode_char(found: re.Match[str]) -> str:
    digits = found[1]
    return "\\" if digits == "\\" else chr(int(digits.removeprefix("+"), 16))


def _text_array(node: exp.Expr) -> exp.Expr:
    """A text[] argument: an unknown-type '{a,b}' literal is that array."""
    if not (isinstance(node, exp.Literal) and node.is_string):
        return _tree(node)
    elements = [e.strip().strip('"') for e in node.this.strip("{}").split(",") if e.strip()]
    return fill("CAST(ARRAY[__items] AS TEXT[])", items=[exp.Literal.string(e) for e in elements])


def _mac_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:
    if name == "trunc" and len(args) == 1 and _is_kind(args[0], "macaddr", "macaddr8"):
        zeros = "00:00:00" if _is_kind(args[0], "macaddr") else "00:00:00:00:00"
        return fill(
            "CAST(LEFT(__v, 9) || __zeros AS TEXT)",
            v=_tree(args[0]),
            zeros=exp.Literal.string(zeros),
        )
    return None


def _is_numeric(node: exp.Expr) -> bool:
    return _cast_to(node, exp.DataType.Type.DECIMAL) or _scale(node) is not None


def _digits(text: str) -> str | None:
    """A number's text as numeric_out writes it; None for what numeric_in would refuse."""
    try:
        number = Decimal(text.strip())
    except InvalidOperation:
        return None
    if number.is_nan():
        return "NaN"
    if number.is_infinite():
        return "Infinity" if number > 0 else "-Infinity"
    return f"{number:f}"


def _numeric_digits(node: exp.Expr) -> exp.Expr:
    """An argument of a numeric row: its digits. A cast to the engine's DECIMAL would keep three of
    a fraction, and could not hold a NaN, an infinity or more than 38 digits, so a numeric of no
    stated size reaches the row uncast: what it reads is its text."""
    if not (isinstance(node, exp.Cast) and _cast_to(node, exp.DataType.Type.DECIMAL)):
        return _tree(node)
    if node.to.expressions:
        return _tree(node)
    held = node.this.unnest()
    digits = _digits(held.this) if isinstance(held, exp.Literal) else None
    if digits is None:
        return _tree(node.this)
    return exp.Literal.string(digits)


def _jsonb_digits(node: exp.Expr) -> exp.Expr:
    """An argument of a jsonb row: a number's digits as jsonb_out writes them, which is how a
    refusal of it quotes it. A string, an object and the like are left as they are."""
    if _cast_to(node, exp.DataType.Type.JSONB) and isinstance(node.this, exp.Literal):
        digits = _digits(node.this.this)
        if digits is not None and digits.lstrip("-")[0].isdigit():
            return fill("CAST(__d AS JSONB)", d=exp.Literal.string(digits))
    return _tree(node)


def _sql(node: exp.Expr) -> str:
    return node.transform(_call).sql(dialect="postgres")


def _tree(node: exp.Expr) -> exp.Expr:
    """A copy of ``node`` with each call in it written as :func:`_call` writes it."""
    return node.transform(_call)


def _as_text(node: exp.Expr) -> exp.Expr:
    return fill("CAST(__v AS TEXT)", v=_tree(node))


def _type_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:  # noqa: PLR0911 -- one per form
    """A call of a function named for a type, as the cast it is."""
    if name == "char" and len(args) == 1 and _is_text(args[0]):
        return fill('CAST(__b AS "char")', b=_first_byte(_tree(args[0])))
    if name == "char" and len(args) == 1 and _cast_to(args[0], *exp.DataType.INTEGER_TYPES):
        return _tree(_char_of_integer(args[0]))
    if name == "xid" and len(args) == 1:  # an xid8's low 32 bits
        return fill("CAST((__v) % 4294967296 AS xid)", v=_tree(args[0]))
    if name == "age" and len(args) == 1 and _is_kind(args[0], "xid"):
        return fill("PROVISA_XID_AGE(__v)", v=_tree(args[0]))
    if name in ("text", "name") and len(args) == 1 and _character_literal(args[0]):
        return None  # the polyfill grid's character literal row: its text without the padding
    if name in _TYPE_CALLS and len(args) == 1:
        to = exp.DataType.build(_TYPE_CALLS[name], dialect="postgres", udt=True)
        return exp.Cast(this=_tree(args[0]), to=to)
    if name == "numeric" and len(args) == 2:  # noqa: PLR2004 -- value and typmod
        typmod = args[1]
        if _is_null(typmod):
            return fill("CAST(NULL AS TEXT)")
        said = _int_said(typmod)
        if said is not None:
            packed = said - 4
            if packed < 0:  # below the header: no precision, the value as it is (numeric.c)
                return _tree(exp.Cast(this=args[0].copy(), to=exp.DataType.build("TEXT")))
            precision = packed >> 16 & 0xFFFF
            scale = ((packed & 0x7FF) ^ 1024) - 1024  # numeric.c's NUMERIC_TYPMOD_SCALE: signed
            if scale < 0 and precision - scale > _DECIMAL_DIGITS:
                # Rounded to a power of ten (half away from zero), more digits allowed than any
                # value holds: no overflow to check (numeric(2.5, 2147483647) is 0). The halfway
                # point is a whole number, so the fraction is dropped first without changing which
                # side of it the value is on.
                whole = fill("CAST(TRUNC(__v) AS DECIMAL(38, 0))", v=_tree(args[0]))
                rounded = fill("ROUND(__w, __s)", w=whole, s=scale)
                return fill("CAST(CAST(__r AS DECIMAL(38, 0)) AS TEXT)", r=rounded)
            sized = exp.Cast(this=_tree(args[0]), to=decimal(packed >> 16, packed & 0xFFFF))
            return fill("CAST(__v AS TEXT)", v=sized)
    if name in _SIZED_CALLS and len(args) == 3:  # noqa: PLR2004 -- value, typmod, explicit
        return _sized(name, _tree(_held_character(args[0])), *(_tree(arg) for arg in args[1:]))
    if name == "bit" and len(args) == 3 and _is_null(args[1]):  # noqa: PLR2004
        return fill("CAST(NULL AS BIT)")
    if name == "bit" and len(args) == 3 and _cast_to(args[0], exp.DataType.Type.BIT):  # noqa: PLR2004
        return _tree(_bit_resized(*args))
    if name == "bit" and len(args) == 2:  # noqa: PLR2004 -- an integer, as so many bits
        return _tree(_integer_bits(args[0], args[1]))
    return None


#: An integer's least and greatest.
_INT_LEAST, _INT_GREATEST = -(2**31), 2**31 - 1
#: The digits DuckDB's DECIMAL holds.
_DECIMAL_DIGITS = 38

#: palloc's greatest request (MaxAllocSize, 1 GB - 1): a character(n) padded past it is XX000.
MAX_ALLOC_SIZE = 1073741823


def _sized(name: str, value: exp.Expr, typmod: exp.Expr, explicit: exp.Expr) -> exp.Expr:
    """bpchar or varchar(value, typmod, explicit), both strict: a typmod below the header says no
    length; a varchar is cut to it, a character(n) cut or padded, by palloc(typmod), which raises
    XX000 past MAX_ALLOC_SIZE. The pad is 0 there: an engine folds a constant RPAD whether or not
    its branch is taken."""
    # The length without the header. An engine evaluates every branch of a CASE, so INT_MIN - 4
    # would overflow in a branch the < 4 test excludes: the typmod is raised to the header first.
    if name == "varchar":
        return fill(
            "CASE WHEN (__t) IS NULL OR (__e) IS NULL THEN NULL WHEN (__t) < 4 THEN __v "
            "ELSE LEFT(__v, (GREATEST((__t), 4) - 4)) END",
            t=typmod,
            e=explicit,
            v=value,
        )
    alloc = raised(
        "XX000",
        exp.Literal.string("invalid memory alloc request size "),
        fill("CAST((__t) AS TEXT)", t=typmod),
    )
    return fill(
        "CASE WHEN (__t) IS NULL OR (__e) IS NULL THEN NULL WHEN (__t) < 4 THEN __v "
        "WHEN (__t) > __max AND LENGTH(__v) <> (GREATEST((__t), 4) - 4) THEN __alloc "
        "ELSE RPAD(__v, CASE WHEN (__t) > __max THEN 0 ELSE (GREATEST((__t), 4) - 4) END, ' ') END",
        alloc=alloc,
        max=MAX_ALLOC_SIZE,
        t=typmod,
        e=explicit,
        v=value,
    )


def _int_said(node: exp.Expr) -> int | None:
    """The integer a constant argument says, through its casts and sign: ``(-7)::integer``."""
    inner = node.unnest()
    while isinstance(inner, exp.Cast):
        inner = inner.this.unnest()
    if isinstance(inner, exp.Neg):
        said = _int_said(inner.this)
        return None if said is None else -said
    if isinstance(inner, exp.Literal) and inner.is_int:
        return int(inner.this)
    if node.unnest() is not inner and isinstance(inner, exp.Literal) and inner.is_string:
        # A quoted integer cast to its type: '-2147483648'::integer. One past an integer is the
        # cast's own 22003, which this leaves to it.
        text = inner.this.strip()
        if not re.fullmatch(r"[+-]?[0-9]+", text) or not _INT_LEAST <= int(text) <= _INT_GREATEST:
            return None
        return int(text)
    return None


def _char_of_integer(value: exp.Expr) -> exp.Expr:
    """ "char"(integer), i4tochar: the byte the integer is, -128 to 127, as charout writes it: a
    byte of the high bit as its octal escape, 0 as nothing. Any other integer is PostgreSQL's
    22003."""
    n = value.copy()
    byte = exp.Paren(this=exp.Add(this=n.copy(), expression=_number(256)))
    octal = exp.Anonymous(this="PRINTF", expressions=[exp.Literal.string("\\%03o"), byte])
    refused = raised("22003", exp.Literal.string('"char" out of range'))
    return exp.Cast(
        this=exp.Case(
            ifs=[
                exp.If(
                    this=exp.Or(
                        this=exp.LT(this=n.copy(), expression=_number(-128)),
                        expression=exp.GT(this=n.copy(), expression=_number(127)),
                    ),
                    true=refused,
                ),
                exp.If(this=exp.LT(this=n.copy(), expression=_number(0)), true=octal),
                exp.If(
                    this=exp.EQ(this=n.copy(), expression=_number(0)), true=exp.Literal.string("")
                ),
            ],
            default=exp.Anonymous(this="CHR", expressions=[n]),
        ),
        to=exp.DataType(
            this=exp.DataType.Type.USERDEFINED, kind=exp.to_identifier("char", quoted=True)
        ),
    )


def _bit_substring(value: exp.Expr, rest: list[exp.Expr]) -> exp.Expr:
    """substring of a bit string, of its text. DuckDB's BIT holds no empty string, which it reads
    as '0': a substring of no bits, PostgreSQL's empty bit string, is refused by name."""
    text = exp.Cast(this=value.copy(), to=exp.DataType.build("TEXT"))
    bits = exp.Substring(
        this=text,
        start=rest[0].copy(),
        length=rest[1].copy() if len(rest) > 1 else None,
    )
    refused = raised("0A000", exp.Literal.string(f"substring {REFUSED}"))
    return exp.Case(
        ifs=[
            exp.If(this=exp.EQ(this=bits.copy(), expression=exp.Literal.string("")), true=refused)
        ],
        default=exp.Cast(this=bits, to=exp.DataType.build("BIT")),
    )


def _number(value: int) -> exp.Expr:
    return exp.Literal.number(value)


def _integer_bits(value: exp.Expr, typmod: exp.Expr) -> exp.Expr:
    """bit(integer, typmod), bitfromint4's: the value's low bits, as many as the typmod says; a
    typmod of 0 or below, or past VARBITMAXLEN, says no length, which is one bit."""
    no_length = exp.or_(
        exp.LTE(this=typmod.copy(), expression=_number(0)),
        exp.GT(this=typmod.copy(), expression=_number(VARBITMAXLEN)),
    )
    width = exp.Case(
        ifs=[exp.If(this=no_length, true=_number(1))],
        default=typmod.copy(),
    )
    huge = exp.DataType.build("HUGEINT", dialect="duckdb")
    mask = exp.Sub(
        this=exp.Paren(
            this=exp.BitwiseLeftShift(
                this=exp.Cast(this=_number(1), to=huge.copy()), expression=exp.Paren(this=width)
            )
        ),
        expression=_number(1),
    )
    bits = exp.BitwiseAnd(
        this=exp.Cast(this=value.copy(), to=huge), expression=exp.Paren(this=mask)
    )
    # DuckDB's bin, not its format of the name, which this module reads as PostgreSQL's format.
    binary = exp.Anonymous(this="BIN", expressions=[bits])
    padded = exp.Anonymous(this="LPAD", expressions=[binary, width.copy(), exp.Literal.string("0")])
    return exp.Cast(this=padded, to=exp.DataType.build("BIT"))


#: varbit.h's greatest bit string length: a longer typmod leaves the value as it is.
VARBITMAXLEN = 2147483640


def _bit_resized(value: exp.Expr, length: exp.Expr, explicit: exp.Expr) -> exp.Expr:
    """bit(bit, length, explicit), the cast to bit(n) as varbit.c's bit() makes it: unchanged for a
    length of 0 or below, past VARBITMAXLEN (INT_MAX - 7) or its own; an explicit cast truncates or
    pads with zeros on the right; an implicit one of another length is PostgreSQL's 22026."""
    text = exp.Cast(this=value.copy(), to=exp.DataType.build("TEXT"))
    own = exp.Length(this=text.copy())
    unchanged = exp.or_(
        exp.LTE(this=length.copy(), expression=_number(0)),
        exp.GT(this=length.copy(), expression=_number(VARBITMAXLEN)),
        exp.EQ(this=own.copy(), expression=length.copy()),
    )
    refused = raised(
        "22026",
        exp.Literal.string("bit string length "),
        exp.Cast(this=own.copy(), to=exp.DataType.build("TEXT")),
        exp.Literal.string(" does not match type bit("),
        exp.Cast(this=length.copy(), to=exp.DataType.build("TEXT")),
        exp.Literal.string(")"),
    )
    # The padded length is 0 wherever the cast does not resize: an engine folds a constant RPAD
    # whether or not its branch is taken, and RPAD to 2^31 bits takes the machine.
    resized = exp.Case(
        ifs=[
            exp.If(
                this=exp.and_(explicit.copy(), exp.Not(this=exp.Paren(this=unchanged.copy()))),
                true=length.copy(),
            )
        ],
        default=_number(0),
    )
    cut = exp.Anonymous(
        this="RPAD",
        expressions=[
            exp.Left(this=text.copy(), expression=resized.copy()),
            resized,
            exp.Literal.string("0"),
        ],
    )
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.Or(this=_is_null_of(length), expression=_is_null_of(explicit)),
                true=exp.Cast(this=exp.Null(), to=exp.DataType.build("BIT")),
            ),
            exp.If(this=unchanged, true=value.copy()),
            exp.If(this=exp.Not(this=explicit.copy()), true=refused),
        ],
        default=exp.Cast(this=cut, to=exp.DataType.build("BIT")),
    )


def _is_null_of(node: exp.Expr) -> exp.Expr:
    return exp.Is(this=node.copy(), expression=exp.Null())


def _int2vector(value: exp.Expr) -> exp.Expr:
    """An int2vector's value: the engine holds a list, and its literal is its numbers."""
    if isinstance(value, exp.Literal):
        numbers = [exp.Literal.number(int(n)) for n in value.this.split()]
        return fill("CAST(ARRAY[__numbers] AS SMALLINT[])", numbers=numbers)
    return fill("CAST(__v AS SMALLINT[])", v=_tree(value))


#: gcd and lcm of a numeric: the UDF that answers each.
_NUMERIC_UDFS = {"gcd": "PROVISA_NUMERIC_GCD", "lcm": "PROVISA_NUMERIC_LCM"}


def _numeric_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:
    if name in ("trim_scale", "min_scale") and len(args) == 1:
        return exp.func(name, _numeric_digits(args[0]), dialect="postgres")
    if name == "int2vectorsend" and len(args) == 1 and _is_kind(args[0], "int2vector"):
        return fill("int2vectorsend(__v)", v=_int2vector(args[0].this))
    if name == "random_normal" and any(isinstance(a, exp.Kwarg) for a in args):
        given = _by_keyword(("mean", "stddev"), ("0.0", "1.0"), args)
        return fill("random_normal(__args)", args=given)
    if name in ("gcd", "lcm") and len(args) == 2 and any(map(_is_numeric, args)):  # noqa: PLR2004
        return exp.Anonymous(
            this=_NUMERIC_UDFS[name], expressions=[_as_text(args[0]), _as_text(args[1])]
        )
    if name == "factorial" and len(args) == 1:
        return fill("PROVISA_FACTORIAL(__v)", v=_tree(args[0]))
    if name == "generate_series" and args and any(map(_is_numeric, args)):
        step = _as_text(args[2]) if len(args) > 2 else exp.null()  # noqa: PLR2004
        series = fill(
            "PROVISA_NUMERIC_SERIES(__a, __b, __step)",
            a=_as_text(args[0]),
            b=_as_text(args[1]),
            step=step,
        )
        if len(args) > 2:  # noqa: PLR2004 -- a step given NULL: strict, no rows, not a step of 1
            series = fill(
                "CASE WHEN __step IS NULL THEN NULL ELSE __series END", step=step, series=series
            )
        return fill("UNNEST(__series)", series=series)
    return None


def _given_null(args: list[exp.Expr], count: int, called: exp.Expr) -> exp.Expr:
    """``called``, an optional-last UDF's call, or NULL where the call gives its ``count``th
    argument and it is NULL."""
    if len(args) < count:
        return called
    return fill(
        "CASE WHEN __v IS NULL THEN NULL ELSE __called END",
        v=_tree(args[count - 1]),
        called=called,
    )


#: get_bit and set_bit of a bytea: the UDF that answers each.
_BIT_UDFS = {"get_bit": "PROVISA_GET_BIT", "set_bit": "PROVISA_SET_BIT"}


def _bytea_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:  # noqa: PLR0911 -- one per function
    if not args or not _is_bytea(args[0]):
        return None
    written = [_tree(a) for a in args]
    if name == "bit_count":
        return fill("PROVISA_BIT_COUNT(__0)", written[0])
    if name in _BIT_UDFS:
        return exp.Anonymous(this=_BIT_UDFS[name], expressions=written)
    # The UDF reads a NULL last argument as none given: a length given NULL is strict's NULL.
    if name in ("substr", "substring"):
        length = written[2] if len(args) > 2 else exp.null()  # noqa: PLR2004
        called = fill("PROVISA_BYTEA_SUBSTR(__0, __1, __2)", written[0], written[1], length)
        return _given_null(args, 3, called)
    if name == "overlay":
        length = written[3] if len(args) > 3 else exp.null()  # noqa: PLR2004
        called = fill("PROVISA_BYTEA_OVERLAY(__0, __1, __2, __3)", *written[:3], length)
        return _given_null(args, 4, called)
    if name == "length" and len(args) == 2:  # noqa: PLR2004 -- a bytea and its encoding
        return fill("PROVISA_ENCODED_LENGTH(__0, __1)", *written)
    if name == "string_agg" and len(args) == 2:  # noqa: PLR2004
        return fill("UNHEX(STRING_AGG(HEX(__0), HEX(__1)))", *written)
    if name in ("position", "strpos") and len(args) == 2 and _is_bytea(args[1]):  # noqa: PLR2004
        # DuckDB's strpos takes no BLOB.
        found = exp.Anonymous(
            this="PROVISA_BYTEA_POSITION", expressions=[args[0].copy(), args[1].copy()]
        )
        return _tree(found)
    return None


def _first_byte(text: exp.Expr) -> exp.Expr:
    """ "char" of a text: its first byte (charin), which charout writes as \\ooo past 0x7F."""
    return fill(
        "CASE WHEN ASCII(LEFT(__t, 1)) < 128 THEN LEFT(__t, 1) ELSE '\\' || "
        "CAST(((CASE WHEN ASCII(LEFT(__t, 1)) < 2048 THEN 192 | (ASCII(LEFT(__t, 1)) >> 6) "
        "WHEN ASCII(LEFT(__t, 1)) < 65536 THEN 224 | (ASCII(LEFT(__t, 1)) >> 12) "
        "ELSE 240 | (ASCII(LEFT(__t, 1)) >> 18) END) >> 6) & 7 AS TEXT) || "
        "CAST(((CASE WHEN ASCII(LEFT(__t, 1)) < 2048 THEN 192 | (ASCII(LEFT(__t, 1)) >> 6) "
        "WHEN ASCII(LEFT(__t, 1)) < 65536 THEN 224 | (ASCII(LEFT(__t, 1)) >> 12) "
        "ELSE 240 | (ASCII(LEFT(__t, 1)) >> 18) END) >> 3) & 7 AS TEXT) || "
        "CAST(((CASE WHEN ASCII(LEFT(__t, 1)) < 2048 THEN 192 | (ASCII(LEFT(__t, 1)) >> 6) "
        "WHEN ASCII(LEFT(__t, 1)) < 65536 THEN 224 | (ASCII(LEFT(__t, 1)) >> 12) "
        "ELSE 240 | (ASCII(LEFT(__t, 1)) >> 18) END) >> 0) & 7 AS TEXT) END",
        t=text,
    )


#: An array element type a statement says -> the kind provisa.federation.duckdb_pg_format writes
#: its output of: the types whose DuckDB text that module reads.
_ELEMENT_KINDS = {
    exp.DataType.Type.SMALLINT: "integer",
    exp.DataType.Type.INT: "integer",
    exp.DataType.Type.BIGINT: "integer",
    exp.DataType.Type.DECIMAL: "numeric",
    exp.DataType.Type.TEXT: "text",
    exp.DataType.Type.VARCHAR: "text",
    exp.DataType.Type.BOOLEAN: "boolean",
    exp.DataType.Type.INTERVAL: "interval",
}


def _is_boolean(node: exp.Expr) -> bool:
    """A value the statement says, or its operator makes, a boolean."""
    if isinstance(node, (exp.Boolean, exp.Predicate, exp.Connector, exp.Not)):
        return True
    return _cast_to(node, exp.DataType.Type.BOOLEAN)


def _literal_kind(node: exp.Expr) -> str | None:
    """The element kind of a literal element of an ARRAY[...] no cast types; None for a NULL."""
    if isinstance(node, exp.Boolean):
        return "boolean"
    if isinstance(node, exp.Literal):
        return "text" if node.is_string else "integer" if node.is_int else "numeric"
    if isinstance(node, exp.Cast):
        return _ELEMENT_KINDS.get(node.to.this, "")
    return None if isinstance(node, exp.Null) else ""


def _array_kind(node: exp.Expr) -> str | None:
    """The element kind of an array argument, None for a value no statement says is an array. A
    kind the output of which no form here writes, or an array of arrays, is refused by name:
    DuckDB's text of it is not array_out's."""
    if isinstance(node, exp.Cast) and node.to.is_type(exp.DataType.Type.ARRAY):
        kind = _ELEMENT_KINDS.get(node.to.expressions[0].this)
    elif isinstance(node, exp.Array):
        kinds = {_literal_kind(e) for e in node.expressions} - {None}
        kind = kinds.pop() if len(kinds) == 1 else "text" if not kinds else None
    else:
        return None
    if not kind:
        raise function_macros.FunctionRefused("format", "duckdb")
    return kind


def _value_text(node: exp.Expr) -> exp.Expr:
    """A format value as its type's output function writes it, which format reads of each value
    (a boolean is t, not the true of its cast to text): the output rows' forms of a boolean, a
    bytea and a character(n), provisa_interval_out of an interval and provisa_array_out of an
    array. A cast to text of any other is its output function's text."""
    if _is_boolean(node):
        return fill("pg_catalog.boolout(__v)", v=_tree(node))
    if _is_bytea(node):
        return fill("pg_catalog.byteaout(__v)", v=_tree(node))
    if _cast_to(node, exp.DataType.Type.CHAR):
        return fill("pg_catalog.bpcharout(__v)", v=_tree(node))
    if _cast_to(node, exp.DataType.Type.INTERVAL):
        return fill("PROVISA_INTERVAL_OUT(__v)", v=_as_text(node))
    kind = _array_kind(node)
    if kind is not None:
        return fill(
            "PROVISA_ARRAY_OUT(CAST(__v AS TEXT[]), __kind)",
            v=_tree(node),
            kind=exp.Literal.string(kind),
        )
    return _as_text(node)


def _format_call(args: list[exp.Expr]) -> exp.Expr:
    """format of a template and its values (varlena.c's text_format), which DuckDB's format of
    the name reads as fmt's {}: each value as its output function writes it, a VARIADIC array's
    elements as theirs."""
    rest = args[1:]
    if len(rest) == 1 and isinstance(rest[0], exp.Variadic):
        array = rest[0].this
        kind = _array_kind(array)
        values = fill("CAST(__v AS TEXT[])", v=_tree(array))
        if kind is not None:
            values = fill(
                "PROVISA_ELEMENTS_OUT(__v, __kind)", v=values, kind=exp.Literal.string(kind)
            )
    else:
        values = fill("CAST([__items] AS TEXT[])", items=[_value_text(a) for a in rest])
    return fill("PROVISA_FORMAT(__t, __values)", t=_as_text(args[0]), values=values)


def _bit_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:
    if not args or not _cast_to(args[0], exp.DataType.Type.BIT):
        return None
    if name in ("substr", "substring"):
        return _tree(_bit_substring(args[0], args[1:]))
    if name in ("position", "strpos") and len(args) == 2:  # noqa: PLR2004
        return fill("STRPOS(__0, __1)", _as_text(args[0]), _as_text(args[1]))
    if name == "overlay":
        value, placing, start = _as_text(args[0]), _as_text(args[1]), _tree(args[2])
        skip = _tree(args[3]) if len(args) > 3 else fill("LENGTH(__p)", p=placing)  # noqa: PLR2004
        return fill(
            "CAST(SUBSTRING(__value, 1, __start - 1) || __placing || "
            "SUBSTRING(__value, __start + __skip) AS BIT)",
            value=value,
            placing=placing,
            start=start,
            skip=skip,
        )
    return None


def _by_keyword(
    names: tuple[str, ...], defaults: tuple[str, ...], args: list[exp.Expr]
) -> list[exp.Expr]:
    """A call's arguments in the order of its parameters: by position, then named as ``=>`` names
    them, with each default (a number's digits) for one not given."""
    given: dict[str, exp.Expr] = {n: exp.Literal.number(d) for n, d in zip(names, defaults)}
    for position, arg in enumerate(args):
        if isinstance(arg, exp.Kwarg):
            given[arg.this.name.lower()] = _tree(arg.expression)
        else:
            given[names[position]] = _tree(arg)
    return list(given.values())


def _ended_at(start: exp.Expr, end: exp.Expr) -> exp.Expr:
    """An end of an overlaps period; pg_proc writes an interval's overload as start + interval."""
    is_interval = isinstance(end, exp.Interval) or _cast_to(end, exp.DataType.Type.INTERVAL)
    return fill("__s + __e", s=start, e=_tree(end)) if is_interval else _tree(end)


def _time_call(name: str, args: list[exp.Expr]) -> exp.Expr | None:  # noqa: PLR0911 -- one per form
    interval = exp.DataType.Type.INTERVAL
    if name == "make_interval":
        given = _by_keyword(_MAKE_INTERVAL, _NO_INTERVAL, args)
        return fill("make_interval_fields(__args)", args=given)
    written = [_tree(a) for a in args]
    if name == "time" and len(args) == 1:  # a value whose type the statement does not say
        return fill("CAST(__0 AS TIME)", *written)
    if name == "time" and len(args) == 2:  # noqa: PLR2004
        return fill("time_scale(__0, __1)", *written)
    if name == "interval" and len(args) == 1:  # pg_proc's other overload takes a typmod
        return fill("time_interval(__0)", *written)
    if name == "interval" and len(args) == 2:  # noqa: PLR2004
        return fill("interval_scale(__0, __1)", *written)
    if name == "timestamp" and len(args) == 2:  # noqa: PLR2004
        if _cast_to(args[1], exp.DataType.Type.TIME):
            return fill("datetime_pl(__0, __1)", *written)
        return fill("timestamp_scale(__0, __1)", *written)
    if name == "overlaps" and len(args) == 4:  # noqa: PLR2004
        first, second = written[0], written[2]
        return fill(
            "overlaps_timestamp(__0, __1, __2, __3)",
            first,
            _ended_at(first, args[1]),
            second,
            _ended_at(second, args[3]),
        )
    if (
        name == "isfinite"
        and len(args) == 1
        and _cast_to(args[0], interval)
        and args[0].this.name.lower().lstrip("+-") == "infinity"
    ):
        return exp.false()  # DuckDB has no infinite interval to hold it in
    if name == "isfinite" and len(args) == 1 and _cast_to(args[0], interval):
        # DuckDB's intervals are finite.
        return fill("CASE WHEN __0 IS NOT NULL THEN TRUE END", *written)
    if name == "date_add" and len(args) == 2:  # noqa: PLR2004
        return fill("CAST(__0 AS TIMESTAMPTZ) + __1", *written)
    if name == "date_add" and len(args) == 3 and isinstance(args[2], exp.Var):  # noqa: PLR2004
        zone = exp.Literal.string(args[2].name)  # sqlglot's unit: a zone
        return fill("TIMEZONE(__z, TIMEZONE(__z, __0) + __1)", *written[:2], z=zone)
    if name == "date_add" and len(args) == 3 and _is_text(args[2]):  # noqa: PLR2004 -- a zone
        return fill("TIMEZONE(__z, TIMEZONE(__z, __0) + __1)", *written[:2], z=written[2])
    if name == "timezone" and len(args) == 2 and _cast_to(args[0], interval):  # noqa: PLR2004
        kinds = exp.DataType.Type
        if _cast_to(args[1], kinds.TIMESTAMPTZ):
            return fill("(TIMEZONE('UTC', __1) + __0)", *written)
        if _cast_to(args[1], kinds.TIMETZ):
            # timetz_izone: a timetz stays a timetz, moved to the zone the interval names
            return fill("TIMEZONE(__0, __1)", *written)
        return fill("(CAST(__1 - __0 AS TIMESTAMP) AT TIME ZONE 'UTC')", *written)
    if name == "sum" and len(args) == 1 and _is_interval(args[0]):
        return _interval_sum(written[0])
    return None


#: The range of an interval's months and days (int32) and of its microseconds (int64).
_INT32 = (-2147483648, 2147483647)
_INT64 = (-9223372036854775808, 9223372036854775807)


def _interval_sum(value: exp.Expr) -> exp.Expr:
    """sum of an interval on DuckDB, field by field as interval_accum adds (a day does not become
    24 hours); a sum past a field's range raises finite_interval_pl's 22008, as PostgreSQL does."""
    months = fill("SUM(EXTRACT(YEAR FROM __v) * 12 + EXTRACT(MONTH FROM __v))", v=value)
    days = fill("SUM(EXTRACT(DAY FROM __v))", v=value)
    micros = fill(
        "SUM(EXTRACT(HOUR FROM __v) * 3600000000 + EXTRACT(MINUTE FROM __v) * 60000000 "
        "+ EXTRACT(MICROSECOND FROM __v))",
        v=value,
    )
    tests = [
        fill("NOT __total BETWEEN __low AND __high", total=total, low=low, high=high)
        for total, (low, high) in ((months, _INT32), (days, _INT32), (micros, _INT64))
    ]
    past = tests[0]
    for test in tests[1:]:
        past = exp.Or(this=past, expression=test)
    return fill(
        "CASE WHEN __past THEN __refused "
        "ELSE TO_MONTHS(CAST(__months AS INT)) + TO_DAYS(CAST(__days AS INT)) + "
        "TO_MICROSECONDS(CAST(__micros AS BIGINT)) END",
        past=past,
        refused=raised("22008", exp.Literal.string("interval out of range")),
        months=months,
        days=days,
        micros=micros,
    )


def _named(node: exp.Expr) -> tuple[str, list[exp.Expr]] | None:
    """The name and arguments of a call of a function a parser class stands for."""
    if isinstance(node, exp.Anonymous):
        name = node.name.lower()
        # pg_syntax reads a call of overlaps as its routine's; its overloads are overlaps' own.
        return "overlaps" if name == pg_syntax.OVERLAPS else name, list(node.expressions)
    if isinstance(node, exp.Overlaps):
        periods = (node.this, node.expression)
        if not all(isinstance(p, exp.Tuple) for p in periods):
            return None  # && of two values of a range or a shape
        return "overlaps", [e for p in periods for e in p.expressions]
    if isinstance(node, exp.Normalize):
        form = node.args.get("form")
        if isinstance(form, (exp.Column, exp.Var)):
            form = exp.Literal.string(form.name)
        return "normalize", [node.this, form or exp.Literal.string("NFC")]
    args = {
        exp.Substring: ("substring", ("this", "start", "length")),
        exp.Factorial: ("factorial", ("this",)),
        exp.ExplodingGenerateSeries: ("generate_series", ("start", "end", "step")),
        exp.GenerateSeries: ("generate_series", ("start", "end", "step")),
        exp.Getbit: ("get_bit", ("this", "expression")),
        exp.Trunc: ("trunc", ("this", "decimals")),
        exp.Explode: ("unnest", ("this",)),
        exp.Unnest: ("unnest", ("expressions",)),
        exp.Overlay: ("overlay", ("this", "expression", "from_", "for_")),
        exp.Length: ("length", ("this", "encoding")),
        exp.GroupConcat: ("string_agg", ("this", "separator")),
        exp.StrPosition: ("position", ("this", "substr")),
        exp.Format: ("format", ("this", "expressions")),
        exp.Sum: ("sum", ("this",)),
        exp.DateAdd: ("date_add", ("this", "expression", "unit")),
        exp.Time: ("time", ("this", "zone")),
        exp.Timestamp: ("timestamp", ("this", "zone")),
        exp.MakeInterval: (
            "make_interval",
            ("year", "month", "week", "day", "hour", "minute", "second"),
        ),
    }.get(type(node))
    if args is None:
        return None
    values = [node.args[k] for k in args[1] if node.args.get(k) is not None]
    flat = [v for value in values for v in (value if isinstance(value, list) else [value])]
    return args[0], flat


def _type_said(value: exp.Expr) -> str | None:
    """pg_typeof of what the statement says and the engine's type does not: a literal of unknown
    type, a type DuckDB holds as another, or a call of pg_typeof. None: the engine's type says it
    (the ``pg_typeof`` macro)."""
    if isinstance(value, exp.Null) or (isinstance(value, exp.Literal) and value.is_string):
        return "unknown"
    if isinstance(value, exp.Cast):
        return _HELD_AS_ANOTHER.get(value.to.this)
    named = _named(value)
    return "regtype" if named is not None and named[0] == "pg_typeof" else None


def _call(node: exp.Expr) -> exp.Expr:
    """A call of an overload DuckDB's function of the name does not take."""
    if isinstance(node, (exp.StrToDate, exp.StrToTime)) and _said_text(node.args.get("format")):
        # A format the statement casts to text ('YYYY-MM-DD'::text) is that format: sqlglot reads
        # PostgreSQL's template into the engine's of a literal alone.
        written = node.args["format"].this.this
        read = pg_syntax.template(written)
        called = node.copy()
        called.set("format", exp.Literal.string(read))
        return called
    if isinstance(node, exp.Dot) and node.this.name.lower() == "pg_catalog":
        inner = _call(node.expression)
        return node if inner is node.expression else inner
    if isinstance(node, exp.UnicodeString) and not node.args.get("escape"):
        # U&'...': sqlglot writes it for DuckDB with its escapes unread.
        return exp.Literal.string(_UNICODE_ESCAPE.sub(_unicode_char, node.this))
    if isinstance(node, exp.BitString):
        # A bit string's digits: sqlglot writes it for DuckDB as an integer, of another length.
        return exp.Cast(this=exp.Literal.string(node.this), to=exp.DataType.build("BIT"))
    xml = pg_xml.rewritten(node, _tree)
    if xml is not None:
        return xml
    named = _named(node)
    if named is None:
        return node
    name, args = named
    if name in _NAMED_OBJECT_SENDS and len(args) == 1 and _names_an_object(args[0]):
        raise function_macros.FunctionRefused(name, "duckdb")
    if name == "generate_subscripts" and len(args) == 2:  # noqa: PLR2004
        # DuckDB's own macro of two arguments reads its dimension with array_length, which
        # refuses any but the first; the form of three answers every dimension.
        return exp.Anonymous(
            this="generate_subscripts", expressions=[*(a.copy() for a in args), exp.false()]
        )
    if name == "generate_series" and len(args) in (3, 4) and _mixed_signs(args[2]):  # noqa: PLR2004
        # DuckDB's range takes no step of months, days and time of different signs.
        raise function_macros.FunctionRefused(name, "duckdb")
    if name == "pg_typeof" and len(args) == 1:
        said = _type_said(args[0])
        return node if said is None else exp.Literal.string(said)
    if name == "pg_get_object_address" and len(args) == 3:  # noqa: PLR2004
        return fill(
            "pg_get_object_address(__0, __1, __2)",
            _tree(args[0]),
            _text_array(args[1]),
            _text_array(args[2]),
        )
    chosen = function_macros.overload(name, args)
    if chosen != name:  # REQ-2171: by the type the statement says, while the cast is there to read
        spell = _tree if chosen in _OF_A_DECIMAL else _SPELLED.get(chosen.split("_")[0], _tree)
        return exp.func(chosen, *(spell(a) for a in args), dialect="postgres")
    form: exp.Expr | None = (
        _type_call(name, args)
        or _numeric_call(name, args)
        or _bytea_call(name, args)
        or _bit_call(name, args)
        or _time_call(name, args)
        or _mac_call(name, args)
    )
    if form is None and name == "position" and isinstance(node, exp.Anonymous) and len(args) == 2:  # noqa: PLR2004
        # pg_catalog.position(a, b) is textpos(a, b): b found in a. sqlglot reads a call of
        # position as SQL's POSITION(b, a), its substring first.
        form = fill("STRPOS(__0, __1)", _tree(args[0]), _tree(args[1]))
    if form is None and name == "format" and args:
        form = _format_call(args)
    trees = [_tree(a) for a in args]
    if form is None and name == "convert" and len(args) == 3:  # noqa: PLR2004
        form = fill("pg_convert(__args)", args=trees)
    if form is None and name == "json_object" and len(args) in (1, 2):
        form = fill("pg_json_object(__args)", args=trees)
    if form is None and name in ("like", "notlike") and len(args) == 2:  # noqa: PLR2004
        # Not sqlglot's LIKE function, whose arguments are SQLite's way round.
        like = _LIKE_FORMS[(name, _is_bytea(args[0]))]
        form = fill(like, value=trees[0], pattern=trees[1])
    if form is None and name == "like_escape" and args and _is_bytea(args[0]):
        form = fill("PROVISA_BYTEA_LIKE_ESCAPE(__args)", args=trees)
    if form is None and (name, len(args)) in _UDF_CALLS:
        form = exp.Anonymous(this=_UDF_CALLS[(name, len(args))], expressions=trees)
    if form is None and name == "regexp_split_to_table" and len(args) == 3:  # noqa: PLR2004
        form = fill("UNNEST(PROVISA_REGEXP_SPLIT_TABLE(__args))", args=trees)
    if form is None and name == "substring" and len(args) == 3 and _is_text(args[1]):  # noqa: PLR2004
        # substring(string SIMILAR pattern ESCAPE escape).
        form = (
            fill("REGEXP_REPLACE(CAST(NULL AS TEXT), '', '')")
            if any(map(_is_null, args))
            else fill("PROVISA_SIMILAR_SUBSTRING(__args)", args=trees)
        )
    return node if form is None else form


#: like(value, pattern) and notlike, by whether the value is a bytea.
_LIKE_FORMS = {
    ("like", True): "PROVISA_BYTEA_LIKE(__value, __pattern)",
    ("notlike", True): "NOT PROVISA_BYTEA_LIKE(__value, __pattern)",
    ("like", False): "__value LIKE __pattern ESCAPE '\\'",
    ("notlike", False): "__value NOT LIKE __pattern ESCAPE '\\'",
}


#: What sqlglot's parser reads as syntax of its own (pg_syntax): PostgreSQL's calls of the name.
_CONVERT = re.compile(r"\bconvert\s*\(", re.IGNORECASE)
#: Every name readable writes again but json_object's, in any spelling.
_HELD_NAMED = re.compile(r"varbit|varying|convert|to_hex", re.IGNORECASE)
#: json_object, which pg_syntax reads as PostgreSQL's call only of an array (pg_syntax.of_array).
_JSON_OBJECT = re.compile(r"\bjson_object\s*\(", re.IGNORECASE)
_BIT_VARYING = re.compile(r"\bbit\s+varying\b", re.IGNORECASE)
#: sqlglot reads to_hex as DuckDB's HEX of any value; a form's HEX of its bytes is written the same.
_TO_HEX = re.compile(r"\"?\bto_hex\"?\s*\(", re.IGNORECASE)
_SPECIAL_LITERAL = re.compile(r"\bB'[01]*'|\bU&'", re.IGNORECASE)


class _HexKept(Postgres):
    """PostgreSQL, with to_hex read as the call it is (not sqlglot's HEX of any value)."""

    class Parser(Postgres.Parser):
        FUNCTIONS = {
            **Postgres.Parser.FUNCTIONS,
            "TO_HEX": lambda args: exp.Anonymous(this="to_hex", expressions=args),
        }


#: PostgreSQL's calls sqlglot reads as syntax of its own, and the form DuckDB's engine has of each.
_FORMS = {"convert": "pg_convert", "json_object": "pg_json_object", "to_hex": "pg_to_hex"}


def _held_anywhere(pg_sql: str) -> bool:
    """Whether :func:`readable` may have anything to write in ``pg_sql``: a call of convert or
    to_hex, a bit varying, or a json_object call pg_syntax reads as PostgreSQL's. json_object of
    keys and values is sqlglot's syntax, which readable leaves: the statement's tokens are read for
    a call of an array, not its tree (the parse is the cost)."""
    # REQ-913: walk-test, read-only tests that only decide whether readable walks the tree
    if any(p.search(pg_sql) for p in (_CONVERT, _BIT_VARYING, _TO_HEX)):
        return True
    if _JSON_OBJECT.search(pg_sql) is None:  # REQ-913: walk-test, decides only the walk
        return False
    if _HELD_NAMED.search(pg_sql) is not None:  # REQ-913: walk-test, decides only the walk
        return True  # a name readable writes again, however written (quoted, qualified)
    try:
        tokens = _HexKept().tokenize(pg_sql)
    except TokenError:
        return True  # readable's parse raises it as it did
    for at, token in enumerate(tokens):
        if token.text.lower() != "json_object" or token.token_type == TokenType.STRING:
            continue
        after = [*tokens[at + 1 : at + 4], None, None]
        if after[0] is None or after[0].token_type != TokenType.L_PAREN:
            continue
        if token.token_type != TokenType.VAR or (at and tokens[at - 1].token_type == TokenType.DOT):
            return True  # quoted, or qualified: read by its tree
        if pg_syntax.of_array(after[1], after[2]):
            return True
    return False


def readable(pg_sql: str) -> str:
    """``pg_sql`` with a call of a function sqlglot reads as syntax its plain call of the form the
    engine has (pg_syntax reads each as PostgreSQL's call): a statement with none is left as it
    is. ``bit varying`` is the bit string the engine holds it as."""
    if not _held_anywhere(pg_sql):
        return pg_sql
    tree, differs, converted = _readable(sqlglot.parse_one(pg_sql, read=_HexKept))
    if not differs:
        return pg_sql
    rendered = tree.sql(dialect="postgres", copy=False)
    return postgres_literals(rendered) if converted else rendered


def readable_tree(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` (``said`` its text, read with to_hex a call) as :func:`readable` writes it."""
    if not _held_anywhere(said):  # REQ-913: walk-test, decides only the walk
        return tree
    tree, _differs, converted = _readable(tree)
    return postgres_literals_tree(tree) if converted else tree


def _readable(tree: exp.Expr) -> tuple[exp.Expr, bool, bool]:
    """``tree`` as :func:`readable` writes it, in place; whether it differs, and whether a call of
    convert was written."""
    converted = False
    differs = False

    def held(node: exp.Expr) -> exp.Expr:
        nonlocal converted
        if isinstance(node, exp.DataType) and node.this == exp.DataType.Type.USERDEFINED:
            if node.args["kind"].name.lower() == "varbit":
                return exp.DataType(this=exp.DataType.Type.BIT, expressions=node.expressions)
        if isinstance(node, exp.Anonymous) and node.name.lower() in _FORMS:
            converted = converted or node.name.lower() == "convert"
            return exp.Anonymous(this=_FORMS[node.name.lower()], expressions=node.expressions)
        return node

    def _watched(node: exp.Expr) -> exp.Expr:
        nonlocal differs
        out = held(node)
        # A replacement always differs: each of _FORMS is another name, varbit another type.
        differs = differs or out is not node
        return out

    return tree.transform(_watched, copy=False), differs, converted


def _calls_mentioned(said: str) -> bool:
    """Whether :func:`typed_calls` may have a call to write in ``said``."""
    return (
        _CALLED.search(said) is not None
        or _SPECIAL_LITERAL.search(said) is not None
        or pg_xml.MENTIONED.search(said) is not None
    )


def typed_calls_tree(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` (``said`` its text, after :func:`readable_tree`) with each call of an overload
    DuckDB's function does not take rewritten, in place."""
    if not _calls_mentioned(said):  # REQ-913: walk-test, decides only the walk
        return tree
    return tree.transform(_call, copy=False)


def before_tree(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` (``said`` its text, after :func:`typed_calls_tree`) with each call DuckDB's own
    function of the name does not carry rewritten, in place."""
    if _NAMED.search(said) is None:  # REQ-913: walk-test, decides only the walk
        return tree
    return tree.transform(_rewrite, copy=False)


def typed_calls(pg_sql: str) -> str:
    """``pg_sql`` with each call of an overload DuckDB's function does not take rewritten."""
    pg_sql = readable(pg_sql)
    if not _calls_mentioned(pg_sql):
        return pg_sql
    rewritten = False

    def _watched(node: exp.Expr) -> exp.Expr:
        nonlocal rewritten
        out = _call(node)
        rewritten = rewritten or out is not node
        return out

    tree = sqlglot.parse_one(pg_sql, read="postgres").transform(_watched, copy=False)
    if not rewritten:
        return pg_sql
    # A root the rewrite lifted out of its parent keeps its copy: the generator reads a root's parent.
    return tree.sql(dialect="postgres", copy=tree.parent is not None)


def _regexp_matches(args: list[exp.Expr]) -> exp.Expr:
    """regexp_matches(string, pattern [, flags]): set-returning, one text[] per match -- the
    groups' texts, or the match's where the pattern has no group -- the first match only without
    the g flag. The group count is the pattern's, so a pattern is a literal."""
    value, pattern = args[0], args[1]
    if _is_null(pattern):
        return fill("UNNEST(CAST(NULL AS VARCHAR[][]))", dialect=_DUCK)
    if not (isinstance(pattern, exp.Literal) and pattern.is_string):
        raise NotImplementedError(
            "regexp_matches: a pattern that is not a literal is not supported; its groups are "
            "counted where the statement is read"
        )
    flags = args[2].this if len(args) > 2 else ""  # noqa: PLR2004
    if set(flags) - {"g", "i"}:
        raise NotImplementedError(f"regexp_matches: flags {flags!r} are not supported")
    source = pattern.this
    written = ("(?i)" if "i" in flags else "") + source
    regex = exp.Literal.string(written)
    groups = range(1, capture_groups(source) + 1) or (0,)
    if "g" in flags:
        items = [
            fill("REGEXP_EXTRACT_ALL(__v, __r, __g)[_m]", v=value, r=regex, g=g, dialect=_DUCK)
            for g in groups
        ]
        return fill(
            "UNNEST(LIST_TRANSFORM(RANGE(1, LEN(REGEXP_EXTRACT_ALL(__v, __r, 0)) + 1), "
            "LAMBDA _m : [__items]))",
            v=value,
            r=regex,
            items=items,
            dialect=_DUCK,
        )
    items = [
        fill("REGEXP_EXTRACT(__v, __r, __g)", v=value, r=regex, g=g, dialect=_DUCK) for g in groups
    ]
    return fill(
        "UNNEST(CASE WHEN REGEXP_MATCHES(__v, __r) THEN [[__items]] "
        "ELSE CAST([] AS VARCHAR[][]) END)",
        v=value,
        r=regex,
        items=items,
        dialect=_DUCK,
    )


_DUCK = "duckdb"


def _encode_escape(value: exp.Expr) -> exp.Expr:
    """encode(bytea, 'escape'): a zero or high byte as \\ooo, a backslash doubled, any other
    byte as its character."""
    return fill(
        "ARRAY_TO_STRING(LIST_TRANSFORM(REGEXP_EXTRACT_ALL(HEX(__v), '..'), LAMBDA _h : "
        "CASE WHEN _h = '5C' THEN '\\\\' "
        "WHEN _h = '00' OR _h >= '80' THEN PRINTF('\\%03o', CAST('0x' || _h AS INT)) "
        "ELSE CHR(CAST('0x' || _h AS INT)) END), '')",
        v=value,
        dialect=_DUCK,
    )


def _decode_escape(value: exp.Expr) -> exp.Expr:
    """decode(text, 'escape'), byteain's escape format: \\ooo (a first digit 0-3) is that byte,
    \\\\ a backslash, any other backslash invalid input (22P02), and any other text its UTF-8
    bytes."""
    invalid = raised(
        "22P02", exp.Literal.string("invalid input syntax for type bytea"), dialect=_DUCK
    )
    return fill(
        "UNHEX(ARRAY_TO_STRING(LIST_TRANSFORM(REGEXP_EXTRACT_ALL(__v, "
        "'\\\\[0-3][0-7][0-7]|\\\\\\\\|\\\\|[^\\\\]+'), LAMBDA _t : "
        "CASE WHEN _t = '\\' THEN __invalid WHEN _t = '\\\\' THEN '5C' "
        "WHEN LEFT(_t, 1) = '\\' THEN PRINTF('%02X', (ASCII(SUBSTR(_t, 2, 1)) - 48) * 64 "
        "+ (ASCII(SUBSTR(_t, 3, 1)) - 48) * 8 + (ASCII(SUBSTR(_t, 4, 1)) - 48) * 1) "
        "ELSE HEX(_t) END), ''))",
        v=value,
        invalid=invalid,
        dialect=_DUCK,
    )


_TO_JSON = "to_json"


def _instant_to_json(value: exp.Expr) -> exp.Expr:
    """to_json(value): an instant as PostgreSQL's JSON writes it, the ISO form with a whole offset
    (2026-07-01T08:00:00.5-04:00), where DuckDB's is its text (REQ-2171). Which it is is the
    value's type, which DuckDB knows and the statement's text does not say."""
    # The value is written once, as the one element of a list the lambda reads: its own to_json
    # calls nest, and a form that wrote it three times grew as 3 to the depth of the nesting.
    return fill(
        "list_transform([__v], x -> CASE WHEN typeof(x) = 'TIMESTAMP WITH TIME ZONE' "
        r"""THEN CAST(regexp_replace(regexp_replace(CAST(to_json(x) AS VARCHAR), """
        r"""'^"(\d+-\d\d-\d\d) ', '"\1T'), '([+-]\d\d)"$', '\1:00"') AS JSON) """
        "ELSE to_json(x) END)[1]",
        v=value,
        dialect=_DUCK,
    )


def _typed_by_its_form(node: exp.Expr) -> bool:
    """Whether this to_json is in a branch of the form ``pg_forms_json.json_encoded`` wrote
    (``CASE WHEN typeof(v) IN ('TIMESTAMP', ...) THEN ... ELSE to_json(v) END``): the instant is
    already told apart there. Written again, each to_json of the form's output would carry the
    whole form, and a statement of nested objects grows past what can be parsed."""
    case = node.find_ancestor(exp.Case)
    if case is None or not case.args.get("ifs"):
        return False
    test = case.args["ifs"][0].this
    return isinstance(test, exp.In) and isinstance(test.this, exp.Typeof)


def _unwrapped(value: exp.Expr) -> exp.Expr:
    while isinstance(value, (exp.Filter, exp.Paren)):
        value = value.this
    return value


def _never_an_instant(value: exp.Expr) -> bool:
    """Whether the value is an object or array built here (a JSON_OBJECT, a JSON_ARRAY, filtered
    or not, or a list of them): its members were each told apart as they were written, so nothing
    is told apart again."""
    value = _unwrapped(value)
    if isinstance(value, exp.ArrayAgg):  # json_agg(json_object(...)): the objects are such
        value = _unwrapped(value.this)
    elif isinstance(value, exp.Array) and value.expressions:
        return all(_never_an_instant(item) for item in value.expressions)
    return isinstance(value, (exp.JSONObject, exp.JSONArray))


def _is_list(value: exp.Expr) -> bool:
    """Whether the value is a list of the statement's own (an ARRAY_AGG or an ARRAY[...]): to_json
    of it holds instants DuckDB writes as its text, by the list's type, which only it knows."""
    return isinstance(_unwrapped(value), (exp.ArrayAgg, exp.Array))


_INSTANT_LISTS = "('TIMESTAMP WITH TIME ZONE[]', 'TIMESTAMP[]')"


def _list_to_json(value: exp.Expr) -> exp.Expr:
    """to_json(list): a list of instants with each written as PostgreSQL's JSON writes it (the ISO
    form, a whole offset), a list of anything else left to to_json. The value is named once, as
    in _instant_to_json."""
    return fill(
        "list_transform([__v], x -> CASE WHEN typeof(x) IN "
        "('TIMESTAMP WITH TIME ZONE[]', 'TIMESTAMP[]') THEN to_json(list_transform(x, e -> "
        r"regexp_replace(regexp_replace(CAST(e AS VARCHAR), '^(\d+-\d\d-\d\d) ', '\1T'), "
        r"'([+-]\d\d)$', '\1:00'))) ELSE to_json(x) END)[1]",
        v=value,
        dialect=_DUCK,
    )


def after(sql: str) -> str:
    """The DuckDB statement with each placeholder ``before`` left written out."""
    lowered = sql.lower()
    placeholders = (
        _REGEXP_MATCHES,
        _ENCODE_ESCAPE,
        _DECODE_ESCAPE,
        _REGEXP_GROUP,
        _DATE_PART,
        _TO_JSON,
    )
    if not any(name in lowered for name in placeholders):
        return sql
    return after_in(sqlglot.parse_one(sql, read="duckdb")).sql(dialect="duckdb")


def after_in(tree: exp.Expr) -> exp.Expr:
    """``tree``, a DuckDB statement, with each placeholder ``before`` left written out."""

    def _written(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Anonymous):
            name = node.name.lower()
            if name == _REGEXP_MATCHES:
                return _regexp_matches(node.expressions)
            if name == _DATE_PART:  # DuckDB's parser would read it as EXTRACT, field not a Var
                return exp.Anonymous(this="DATE_PART", expressions=node.expressions)
            if name == _REGEXP_GROUP:
                return fill("REGEXP_EXTRACT(__0, __1, __2)", *node.expressions, dialect=_DUCK)
            if name == _ENCODE_ESCAPE:
                return _encode_escape(node.expressions[0].transform(_written))
            if name == _DECODE_ESCAPE:
                return _decode_escape(node.expressions[0].transform(_written))
            if name == _TO_JSON and len(node.expressions) == 1:
                value = node.expressions[0]
                listed = _is_list(value)
                # A list is told apart here even in the branch of the scalar form, whose
                # typeof test names no list.
                if (not listed and _typed_by_its_form(node)) or _never_an_instant(value):
                    return node
                # Its value's own placeholders written first: the form replacing the call is
                # not walked again.
                form = _list_to_json if listed else _instant_to_json
                return form(value.transform(_written))
        return node

    return tree.transform(_written, copy=False)
