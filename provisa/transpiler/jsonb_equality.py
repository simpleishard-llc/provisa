# Copyright (c) 2026 Kenneth Stott
# Canary: 54466c86-9f40-4112-bbb0-6342e6fd5c03
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's ``jsonb = jsonb`` of a value and a constant, on an engine with no jsonb (REQ-2398).

An engine's own ``=`` compares two JSON values' texts (DuckDB, ClickHouse) or their numbers' texts
(Trino). jsonb compares documents: spacing and key order are nothing, the last of a repeated key is
its value, and numbers are equal by value (1 = 1.0 = 1e0). The constant is known as the statement is
written, so its equality is written out of the engine's own JSON functions: the value is an object
of exactly these keys, each member equal to the constant's, and so on down to the scalars.

DuckDB and ClickHouse (``_ByLevel``) keep a repeated key and read a JSON number as a double, which
would make two long decimals equal. There the value's text is marked first: each string ``"x"``
becomes ``"sx"`` and each number ``1.50`` becomes ``"n1.50"``, so a number reaches its comparison in
its own digits. The document is then read one level at a time, each level's values once: a level's
lambda holds no other level's, as DuckDB binds a lambda's body twice at each depth.

Trino's JSON type (``_on_trino``) has already dropped the repeated keys and keeps a number's digits,
so each part is read by its path."""

# Requirements: REQ-2398, REQ-2236

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import sqlglot.expressions as exp

from provisa.core.pg_error import PostgresError
from provisa.transpiler.form_templates import fill

#: The pieces of a JSON text: a string with its quotes, a number, or what is between them.
_PIECES = r'"(?:[^"\\]|\\.)*"|[-0-9][-+.eE0-9]*|[^-"0-9]+'
#: A marked number's sign, whole digits, fraction digits and exponent.
_MARKED = "^n(-?)([0-9]+)[.]?([0-9]*)[eE]?[+]?(-?[0-9]*)$"
#: A marked zero, however written.
_ZERO = "^n-?0+([.]0+)?([eE][-+]?[0-9]+)?$"

#: The digits PostgreSQL's numeric, so its jsonb, holds before the decimal point.
_WHOLE_DIGITS = 131072


@dataclass(frozen=True)
class _ByLevel:
    """An engine's forms. A state is a list of one record: whether every level so far is equal, and
    the next level's values, in the constant's order. ``_s`` is the state in a level's test; ``__i``
    is a value's place in its level, ``__s`` a constant text, ``__n`` a count."""

    #: The first state, of ``__v`` the column's value.
    start: str
    #: A state's next: ``__test`` of its level's values, and ``__next``, the members they hold.
    level: str
    #: A last state's answer.
    answer: str
    #: A level's value's member of key ``__s``, and its element at ``__n``, from 1.
    member: str
    element: str
    an_object: str
    an_array: str
    text: str
    null: str
    zero: str
    #: ``__digits`` without leading and last zeros, ``__sign``, and ``__e`` the power of ten of its
    #: last digit.
    number: str


# A repeated key's members are read in reverse, so its first place is its last member's.
_DUCKDB = _ByLevel(
    start="[struct_pack(ok := TRUE, vs := [CAST(array_to_string(list_transform("
    "regexp_extract_all(CAST(__v AS VARCHAR), __pieces), "
    "LAMBDA _t : CASE WHEN starts_with(_t, '\"') THEN '\"s' || substr(_t, 2) "
    "WHEN contains('-0123456789', substr(_t, 1, 1)) THEN '\"n' || _t || '\"' ELSE _t END), '') "
    "AS JSON)])]",
    level="list_transform(list_transform(__state, LAMBDA _s : struct_pack(ok := _s.ok, "
    "r := list_transform(_s.vs, LAMBDA _v : struct_pack(t := json_type(_v), "
    "k := list_reverse(json_keys(_v)), m := list_reverse(json_extract(_v, '$.*')), "
    "e := json_extract(_v, '$[*]'), s := json_extract_string(_v, '$'), "
    "n := regexp_extract(json_extract_string(_v, '$'), __marked, ['s', 'i', 'f', 'e']))))), "
    "LAMBDA _s : struct_pack(ok := _s.ok AND __test, vs := [__next]))",
    answer="struct_extract(list_extract(__state, 1), 'ok')",
    member="list_extract(list_extract(_s.r, __i).m, list_position(list_extract(_s.r, __i).k, __s))",
    element="list_extract(list_extract(_s.r, __i).e, __n)",
    an_object="list_extract(_s.r, __i).t = 'OBJECT' "
    "AND len(list_distinct(list_extract(_s.r, __i).k)) = __n",
    an_array="list_extract(_s.r, __i).t = 'ARRAY' AND len(list_extract(_s.r, __i).e) = __n",
    text="list_extract(_s.r, __i).s = __s",
    null="list_extract(_s.r, __i).t = 'NULL'",
    zero="regexp_matches(list_extract(_s.r, __i).s, __s)",
    number="list_extract(_s.r, __i).n.s = __sign "
    "AND trim(list_extract(_s.r, __i).n.i || list_extract(_s.r, __i).n.f, '0') = __digits "
    "AND TRY_CAST(CASE WHEN list_extract(_s.r, __i).n.e = '' THEN '0' "
    "ELSE list_extract(_s.r, __i).n.e END AS BIGINT) + length(list_extract(_s.r, __i).n.i) "
    "- length(rtrim(list_extract(_s.r, __i).n.i || list_extract(_s.r, __i).n.f, '0')) = __e",
)
_CLICKHOUSE = _ByLevel(
    start="[(true, [trimBoth(arrayStringConcat(arrayMap(_t -> multiIf(startsWith(_t, '\"'), "
    "concat('\"s', substring(_t, 2)), position('-0123456789', substring(_t, 1, 1)) > 0, "
    "concat('\"n', _t, '\"'), _t), extractAll(assumeNotNull(__v), __pieces)), ''))])]",
    level="arrayMap(_s -> (ifNull(_s.1 AND __test, false), [__next]), arrayMap(_s -> (_s.1, "
    "arrayMap(_v -> (JSONType(_v), arrayReverse(JSONExtractKeysAndValuesRaw(_v)), "
    "JSONExtractArrayRaw(_v), _v, JSONExtractString(_v), "
    "extractGroups(JSONExtractString(_v), __marked)), _s.2)), __state))",
    answer="tupleElement(arrayElement(__state, 1), 1)",
    # No such key: the empty text, which is no JSON value.
    member="tupleElement(arrayFirst(_m -> _m.1 = __s, tupleElement(arrayElement(_s.2, __i), 2)), 2)",
    element="arrayElement(tupleElement(arrayElement(_s.2, __i), 3), __n)",
    an_object="tupleElement(arrayElement(_s.2, __i), 1) = 'Object' AND length(arrayDistinct("
    "arrayMap(_m -> _m.1, tupleElement(arrayElement(_s.2, __i), 2)))) = __n",
    an_array="tupleElement(arrayElement(_s.2, __i), 1) = 'Array' "
    "AND length(tupleElement(arrayElement(_s.2, __i), 3)) = __n",
    # A string's own text; true's and false's, as raw.
    text="if(tupleElement(arrayElement(_s.2, __i), 1) = 'String', "
    "tupleElement(arrayElement(_s.2, __i), 5), tupleElement(arrayElement(_s.2, __i), 4)) = __s",
    null="tupleElement(arrayElement(_s.2, __i), 4) = 'null'",
    zero="match(tupleElement(arrayElement(_s.2, __i), 5), __s)",
    number="arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 1) = __sign "
    "AND trim(BOTH '0' FROM concat(arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 2), "
    "arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 3))) = __digits "
    "AND toInt64OrNull(if(arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 4) = '', '0', "
    "arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 4))) "
    "+ length(arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 2)) "
    "- length(trim(TRAILING '0' FROM concat("
    "arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 2), "
    "arrayElement(tupleElement(arrayElement(_s.2, __i), 6), 3)))) = __e",
)
_BY_LEVEL = {"duckdb": _DUCKDB, "clickhouse": _CLICKHOUSE}
_TRINO = frozenset({"trino", "presto", "athena"})
#: The dialects with a form; on any other the comparison is refused by name.
WRITTEN = frozenset(_BY_LEVEL) | _TRINO


def _text(value: str) -> exp.Expr:
    return exp.Literal.string(value)


def _refuse_constant(said: str) -> Any:
    raise PostgresError("22P02", f"invalid input syntax for type json: {said}")


def _number(said: str) -> Decimal:
    number = Decimal(said)
    if number.adjusted() >= _WHOLE_DIGITS and not number.is_zero():
        raise PostgresError("22003", "value overflows numeric format")
    return number


def _parsed(text: str) -> Any:
    try:
        return json.loads(
            text, parse_float=_number, parse_int=_number, parse_constant=_refuse_constant
        )
    except json.JSONDecodeError as error:
        raise PostgresError("22P02", "invalid input syntax for type json") from error


def _by_level(value: exp.Expr, constant: Any, dialect: str) -> exp.Expr:
    """``value`` equal to ``constant``, a level of the constant at a time."""
    engine = _BY_LEVEL[dialect]
    state = fill(engine.start, dialect=dialect, v=value, pieces=_text(_PIECES))
    level = [constant]
    while level:
        tests: list[exp.Expr] = []
        members: list[exp.Expr] = []
        below: list[Any] = []
        for place, part in enumerate(level, start=1):
            tests.append(_test(engine, dialect, place, part))
            if isinstance(part, dict):
                for key, member in part.items():
                    named = _text(f"s{key}")
                    members.append(fill(engine.member, dialect=dialect, i=place, s=named))
                    below.append(member)
            elif isinstance(part, list):
                for at, element in enumerate(part, start=1):
                    members.append(fill(engine.element, dialect=dialect, i=place, n=at))
                    below.append(element)
        state = fill(
            engine.level,
            dialect=dialect,
            state=state,
            marked=_text(_MARKED),
            test=exp.and_(*tests, copy=False),
            next=members,
        )
        level = below
    return fill(engine.answer, dialect=dialect, state=state)


def _test(engine: _ByLevel, dialect: str, place: int, part: Any) -> exp.Expr:
    """The test of the value at ``place`` of its level: a container's kind and count, or a scalar."""
    if isinstance(part, (dict, list)):
        form = engine.an_object if isinstance(part, dict) else engine.an_array
        return fill(form, dialect=dialect, i=place, n=len(part))
    if part is None:
        return fill(engine.null, dialect=dialect, i=place)
    if isinstance(part, bool):
        return fill(engine.text, dialect=dialect, i=place, s=_text("true" if part else "false"))
    if isinstance(part, str):
        return fill(engine.text, dialect=dialect, i=place, s=_text(f"s{part}"))
    sign, digits, power = _digits(part)
    if not digits:
        return fill(engine.zero, dialect=dialect, i=place, s=_text(_ZERO))
    return fill(
        engine.number,
        dialect=dialect,
        i=place,
        sign=_text(sign),
        digits=_text(digits),
        e=exp.Literal.number(power),
    )


def _digits(number: Decimal) -> tuple[str, str, int]:
    """A number's sign ("-" or nothing), its digits without leading and last zeros (none of zero),
    and the power of ten of the last of them."""
    sign, digits, exponent = number.as_tuple()
    assert isinstance(exponent, int)  # _refuse_constant refuses NaN and Infinity
    written = "".join(map(str, digits)).lstrip("0")
    kept = written.rstrip("0")
    return "-" if sign else "", kept, exponent + len(written) - len(kept)


def _on_trino(value: exp.Expr, constant: Any, dialect: str, path: str = "$") -> exp.Expr:
    """``value``'s part at ``path`` equal to ``constant``."""
    read = fill("json_extract(__v, __path)", dialect=dialect, v=value, path=_text(path))
    part = value if path == "$" else read
    if isinstance(constant, dict):
        count = "cardinality(TRY_CAST(__v AS MAP(VARCHAR, JSON))) = __n"
        tests = [fill(count, dialect=dialect, v=part, n=len(constant))]
        for key, member in constant.items():
            quoted = key.replace("\\", "\\\\").replace('"', '\\"')
            tests.append(_on_trino(value, member, dialect, f'{path}["{quoted}"]'))
        return exp.and_(*tests, copy=False)
    if isinstance(constant, list):
        count = "cardinality(TRY_CAST(__v AS ARRAY(JSON))) = __n"
        tests = [fill(count, dialect=dialect, v=part, n=len(constant))]
        tests += [
            _on_trino(value, element, dialect, f"{path}[{at}]")
            for at, element in enumerate(constant)
        ]
        return exp.and_(*tests, copy=False)
    if isinstance(constant, Decimal):
        return _trino_number(part, constant, dialect)
    return exp.EQ(this=part.copy(), expression=exp.ParseJSON(this=_text(json.dumps(constant))))


#: A number's JSON text in Trino, named ``_x``: the test ``_ByLevel.number`` is.
_TRINO_NUMBER = (
    "element_at(transform(ARRAY[json_format(__v)], _x -> "
    "regexp_extract(_x, __pattern, 1) = __sign "
    "AND trim(BOTH '0' FROM regexp_extract(_x, __pattern, 2) || regexp_extract(_x, __pattern, 3)) "
    "= __digits AND COALESCE(TRY_CAST(regexp_extract(_x, __pattern, 4) AS BIGINT), 0) "
    "+ length(regexp_extract(_x, __pattern, 2)) - length(trim(TRAILING '0' FROM "
    "regexp_extract(_x, __pattern, 2) || regexp_extract(_x, __pattern, 3))) = __e), 1)"
)


def _trino_number(part: exp.Expr, constant: Decimal, dialect: str) -> exp.Expr:
    """``part`` a number equal to ``constant``: by its digits, which Trino keeps, or as the
    constant reads there, where an older JSON type (Presto's) has rounded both to a double."""
    read = exp.ParseJSON(this=_text(str(constant)))
    sign, digits, power = _digits(constant)
    if not digits:
        zero = _text(_ZERO.replace("^n", "^"))
        return fill("regexp_like(json_format(__v), __s)", dialect=dialect, v=part, s=zero)
    by_digits = fill(
        _TRINO_NUMBER,
        dialect=dialect,
        v=part,
        pattern=_text(_MARKED.replace("^n", "^")),
        sign=_text(sign),
        digits=_text(digits),
        e=exp.Literal.number(power),
    )
    return fill(
        "(__v = __read OR __by_digits)", dialect=dialect, v=part, read=read, by_digits=by_digits
    )


def constant(node: exp.Expr) -> str | None:
    """The text of a jsonb constant written in the statement; None for any other value."""
    cast = node.unnest()
    if not isinstance(cast, exp.Cast) or not cast.is_type("jsonb"):
        return None
    held = cast.this.unnest()
    return str(held.this) if isinstance(held, exp.Literal) and held.is_string else None


def with_a_constant(node: exp.EQ | exp.NEQ) -> bool:
    """Whether one side of ``node``, and one alone, is a jsonb constant."""
    return (constant(node.this) is None) != (constant(node.expression) is None)


def compared(node: exp.EQ | exp.NEQ, dialect: str) -> exp.Expr:
    """``node``, a comparison of a value with a jsonb constant (``with_a_constant``), as
    ``dialect``'s test of it: NULL of a NULL value, as ``=`` is."""
    text, value = constant(node.expression), node.this
    if text is None:
        text, value = constant(node.this), node.expression
    assert text is not None
    write = _on_trino if dialect in _TRINO else _by_level
    # A part that is absent is NULL, and a conjunction of it never true: no such document.
    form = "CASE WHEN __v IS NULL THEN NULL ELSE COALESCE(__equal, FALSE) END"
    equal = fill(form, dialect=dialect, v=value, equal=write(value, _parsed(text), dialect))
    return equal if isinstance(node, exp.EQ) else exp.Not(this=exp.Paren(this=equal))
