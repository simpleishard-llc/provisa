# Copyright (c) 2026 Kenneth Stott
# Canary: 3d8a6c14-52fb-4e09-9b7d-e14f70c2a865
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sentences a form, a macro or a function of Provisa's raises over a row (REQ-2167), each
written here whole, without the value it quotes and the size of a type it names (REQ-2087). A marked
error of a statement that reads rows is told in its words only where they are one of them, under an
SQLSTATE listed here. Any other is told by its condition's name."""

# Requirements: REQ-2087, REQ-2167, REQ-2236

from __future__ import annotations

import functools
import re

from provisa.core.cypher_refusal import is_refusal

#: The SQLSTATEs Provisa raises with.
STATES = frozenset(
    """
    0A000 21000 22000 22001 22003 22004 22007 22008 2200F 2200L 2200M 2200S 2200T 22011 22012
    22013 22014 22016 2201B 2201E 2201F 22021 22023 22025 22026 2202E 22030 22033 22038 22039
    2203A 2203C 2203D 22P02 22P05 25006 28000 28P01 34000 3F000 42501 42601 42602 42704 42804
    42809 42846 42883 42P01 42P22 54000 54001 55000 55P02 58P01 XX000
    """.split()
)

#: Those of a value (classes 21 and 22) that name no type and no function.
_SENTENCES = frozenset(
    line.strip()
    for line in """
    JSON object does not contain key
    JSON value must not be null
    OID out of range
    a negative number raised to a non-integer power yields a complex result
    argument is not an object
    argument list must have even number of elements
    argument must be empty or one-dimensional array
    argument of nth_value must be greater than zero
    argument of ntile must be greater than zero
    array must have even number of elements
    array must have two columns
    array of weight is too short
    array of weight must be one-dimensional
    array of weight must not contain nulls
    bigint out of range
    bit index out of valid range
    bit string length does not match type bit
    bit string too long for type bit varying
    cannot AND bit strings of different sizes
    cannot OR bit strings of different sizes
    cannot XOR bit strings of different sizes
    cannot accumulate arrays of different dimensionality
    cannot accumulate empty arrays
    cannot concatenate incompatible arrays
    cannot deconstruct a scalar
    cannot deconstruct an array as an object
    cannot delete from object using integer index
    cannot delete from scalar
    cannot extract elements from a scalar
    cannot extract elements from an object
    cannot replace existing key
    cannot subtract infinite dates
    cannot take logarithm of a negative number
    cannot take logarithm of zero
    cannot take square root of a negative number
    character number must be positive
    column path filter must not be empty string
    could not parse XML document
    date out of range
    date out of range for timestamp
    date/time field value out of range
    dimension array or low bound array cannot be null
    division by zero
    duplicate JSON object key value
    empty XPath expression
    factorial of a negative number is undefined
    field name must not be null
    flag array element is not a string
    initial position must not be null
    input is out of range
    integer out of range
    interval out of range
    invalid INTERVAL type modifier
    invalid NUMERIC type modifier
    invalid WAL file name
    invalid XML comment
    invalid XML document
    invalid XML processing instruction
    invalid array for XML namespace mapping
    invalid cidr value
    invalid destination encoding name
    invalid escape string
    invalid hexadecimal digit
    invalid preceding or following size in window function
    invalid query
    invalid regular expression option
    invalid size
    invalid source encoding name
    invalid statistics kind
    invalid type modifier
    invalid value for parameter
    is not a valid binary digit
    is not a valid hexadecimal digit
    jsonpath array accessor can only be applied to an array
    jsonpath array subscript is not a single numeric value
    jsonpath array subscript is out of bounds
    jsonpath member accessor can only be applied to an object
    jsonpath wildcard array accessor can only be applied to an array
    jsonpath wildcard member accessor can only be applied to an object
    key value must be scalar, not array, composite, or json
    lexeme array may not contain empty strings
    lexeme array may not contain nulls
    lower bound must be less than or equal to upper bound
    macaddr8 data out of range to convert to macaddr
    malformed array literal
    malformed multirange literal
    malformed range literal
    malformed record literal
    mismatched array dimensions
    money out of range
    more than one value returned by column XPath expression
    multirange values cannot contain null members
    negative substring length not allowed
    neither namespace name nor URI may be null
    not an XML document
    null array element not allowed in this context
    null value not allowed for object key
    null values cannot be formatted as an SQL identifier
    null_value_treatment must be
    numeric field overflow
    origin out of range
    pg_lsn out of range
    range constructor flags argument must not be null
    range lower bound must be less than or equal to range upper bound
    requested length cannot be negative
    result is out of range
    result of range difference would not be contiguous
    result of range union would not be contiguous
    row filter expression must not be null
    row path filter must not be empty string
    single boolean result is expected
    smallint out of range
    step size cannot equal zero
    string is not a valid identifier
    thresholds must be one-dimensional array
    time zone not recognized
    timestamp cannot be NaN
    timestamp out of range
    too few arguments for format()
    typmod array must be one-dimensional
    unrecognized encoding
    unrecognized format() type specifier
    unrecognized object type
    unrecognized privilege type
    unrecognized reset target
    unrecognized weight
    unterminated format() type specifier
    value overflows numeric format
    weight array may not contain nulls
    weight out of range
    wrong flag in flag array
    wrong flag type, only arrays and scalars are allowed
    wrong number of array subscripts
    zero raised to a negative power is undefined
    """.splitlines()
    if line.strip()
)

#: PostgreSQL's types as its messages write them, without a size.
_TYPES = frozenset(
    """
    aclitem|bigint|bit|bit varying|boolean|box|box2d|box3d|bpchar|bytea|char|character
    character varying|cid|cidr|circle|cstring|date|datemultirange|daterange|double precision
    geography|geometry|gtsvector|inet|int|int2|int2vector|int4|int4multirange|int4range|int8
    int8multirange|int8range|integer|interval|json|jsonb|jsonpath|line|lseg|macaddr|macaddr8|money
    name|numeric|nummultirange|numrange|oid|oidvector|path|pg_lsn|pg_snapshot|point|polygon|real
    record|refcursor|regclass|regcollation|regconfig|regdictionary|regnamespace|regoper|regoperator
    regproc|regprocedure|regrole|regtype|smallint|text|tid|time|time with time zone
    time without time zone|timestamp|timestamp with time zone|timestamp without time zone|timestamptz
    timetz|tsmultirange|tsquery|tsrange|tstzmultirange|tstzrange|tsvector|txid_snapshot|uuid
    varchar|vector|xid|xid8|xml
    """.replace("\n", "|")
    .replace("  ", "")
    .split("|")
) - {""}
_OF_A_TYPE = re.compile(
    r"(?:invalid input syntax for type|(?:value )?is out of range for type"
    r"|value out of range for type|value too long for type"
    r"|cannot cast jsonb (?:array|boolean|null|numeric|object|string) to type)"
    r" (?P<type>[a-z0-9_ ]+?)(?:\[\])*"
)
_OF_A_FUNCTION = re.compile(
    r"cannot call (?P<called>\w+) on (?:a scalar|an array|an object|a non-array|a non-object)"
    r"|argument of (?P<given>\w+) must be an array of objects"
    r"|(?P<option>\w+)\(\) does not support the option"
)
#: Provisa's refusal of a call by name (REQ-2236): the function, what of it, and the engine.
_BY_NAME = re.compile(
    r"(?P<function>\w+)(?: does not read this value"
    r"|\(\)(?: of (?:an infinite value(?: that is no literal)?"
    r"|a pattern RE2 reads otherwise than PostgreSQL"
    r"|a pattern of alternatives or quantifiers RE2 matches otherwise than PostgreSQL"
    r"|a pattern that matches the empty text"
    r"|a (?:NULL text|pattern|value) that is no literal"
    r"|a first group that may take no part in the match|a length past (?:1000000|10485760)"
    r"|a time no row reads|a year BC to the microsecond|an interval|NaN or infinity"
    r"|arrays of different dimensions"
    r"|an array of (?:two dimensions|more than one dimension) read by another call))?"
    r" has no form on (?:athena|clickhouse|duckdb(?: \(no crypto extension\))?|mysql|postgres"
    r"|presto|trino))"
)


@functools.lru_cache(maxsize=1)
def _functions() -> frozenset[str]:
    """The names of the functions a client calls: PostgreSQL's own, and those of its extensions and
    of the engines that a form refuses."""
    from provisa.pgcatalog_core.pg17_procs import PROCS

    return frozenset(proc[1] for proc in PROCS) | _OTHERS


#: What a form refuses that pg_proc does not list by that name.
_OTHERS = frozenset({"extract", "greatest", "least", "coalesce", "nullif", "trim"})


def raised_whole(sqlstate: str, message: str) -> bool:
    """Whether ``message``, without a value it quotes or a type's size, is a sentence Provisa raises
    with ``sqlstate`` over a row."""
    if is_refusal(message):  # a Cypher statement's
        return True
    if sqlstate == "0A000":
        refused = _BY_NAME.fullmatch(message)
        return refused is not None and refused["function"] in _functions()
    if sqlstate[:2] not in ("21", "22"):
        return False
    if message in _SENTENCES:
        return True
    typed = _OF_A_TYPE.fullmatch(message)
    if typed is not None:
        return typed["type"] in _TYPES
    called = _OF_A_FUNCTION.fullmatch(message)
    return called is not None and called[called.lastgroup or 0] in _functions()
