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
written here whole, without the value it quotes (REQ-2087), under the one SQLSTATE it is raised
with. A marked error of a statement that reads rows is told in its words only where they are one of
them under its SQLSTATE. Any other is told by its condition's name.

A client can know the mark and raise under it a text it makes of a row, so nothing in a sentence
told is a statement's to choose. One raised alike of several types, functions or operators, each
named in it (``integer out of range``), is not listed, and is told by its condition."""

# Requirements: REQ-2087, REQ-2167, REQ-2236

from __future__ import annotations

from provisa.core.cypher_refusal import LIST_COMPARE_TOO_DEEP, RANGE_STEP_ZERO

#: The SQLSTATEs Provisa raises with.
STATES = frozenset(
    """
    0A000 21000 22000 22001 22003 22004 22007 22008 2200F 2200L 2200M 2200S 2200T 22011 22012
    22013 22014 22016 2201B 2201E 2201F 2201G 22021 22023 22025 22026 2202E 22030 22033 22038 22039
    2203A 2203C 2203D 22P02 22P05 25006 28000 28P01 34000 3F000 42501 42601 42602 42704 42804
    42809 42846 42883 42P01 42P22 54000 54001 55000 55P02 58P01 XX000
    """.split()
)

#: Each SQLSTATE's sentences.
_RAISED_WITH = {
    "21000": """
        MERGE command cannot affect row a second time
        more than one value returned by column XPath expression
    """,
    "22000": """
        argument must be empty or one-dimensional array
        column path filter must not be empty string
        empty XPath expression
        invalid array for XML namespace mapping
        invalid query
        range constructor flags argument must not be null
        range lower bound must be less than or equal to range upper bound
        result of range difference would not be contiguous
        result of range union would not be contiguous
        row path filter must not be empty string
    """,
    "22003": """
        factorial of a negative number is undefined
        input is out of range
        macaddr8 data out of range to convert to macaddr
        numeric field overflow
        result is out of range
        value overflows numeric format
    """,
    "22004": """
        JSON value must not be null
        array of weight must not contain nulls
        dimension array or low bound array cannot be null
        initial position must not be null
        lexeme array may not contain nulls
        multirange values cannot contain null members
        neither namespace name nor URI may be null
        null array element not allowed in this context
        null value not allowed for object key
        null values cannot be formatted as an SQL identifier
        row filter expression must not be null
        thresholds array must not contain NULLs
        weight array may not contain nulls
    """,
    "22008": """
        cannot subtract infinite dates
        date out of range for timestamp
        date/time field value out of range
        origin out of range
        timestamp cannot be NaN
    """,
    "2200F": """
        lexeme array may not contain empty strings
    """,
    "2200L": """
        not an XML document
    """,
    "2200M": """
        could not parse XML document
        invalid XML document
    """,
    "2200S": """
        invalid XML comment
    """,
    "2200T": """
        invalid XML processing instruction
    """,
    "22011": """
        negative substring length not allowed
    """,
    "22012": """
        division by zero
    """,
    "22013": """
        invalid preceding or following size in window function
    """,
    "2201E": """
        cannot take logarithm of a negative number
        cannot take logarithm of zero
    """,
    "2201F": """
        a negative number raised to a non-integer power yields a complex result
        cannot take square root of a negative number
        zero raised to a negative power is undefined
    """,
    "2201G": """
        count must be greater than zero
        lower and upper bounds must be finite
        lower bound cannot equal upper bound
        operand, lower bound, and upper bound cannot be NaN
    """,
    "22023": """
        argument is not an object
        argument list must have even number of elements
        cannot deconstruct a scalar
        cannot deconstruct an array as an object
        cannot delete from object using integer index
        cannot delete from scalar
        cannot extract elements from a scalar
        cannot extract elements from an object
        cannot replace existing key
        character number must be positive
        field name must not be null
        field position must not be zero
        flag array element is not a string
        invalid WAL file name
        invalid destination encoding name
        invalid hexadecimal digit
        invalid regular expression option
        invalid size
        invalid source encoding name
        invalid statistics kind
        invalid type modifier
        invalid value for parameter
        key value must be scalar, not array, composite, or json
        lower bound must be less than or equal to upper bound
        null_value_treatment must be
        open path cannot be converted to polygon
        requested length cannot be negative
        step size cannot equal zero
        string is not a valid identifier
        time zone not recognized
        too few arguments for format()
        unrecognized encoding
        unrecognized format() type specifier
        unrecognized object type
        unrecognized privilege type
        unrecognized reset target
        unrecognized weight
        unterminated format() type specifier
        weight out of range
        wrong flag in flag array
        wrong flag type, only arrays and scalars are allowed
    """,
    "22025": """
        invalid escape string
    """,
    "2202E": """
        array must have even number of elements
        array must have two columns
        array of weight is too short
        array of weight must be one-dimensional
        bit index out of valid range
        cannot accumulate arrays of different dimensionality
        cannot accumulate empty arrays
        cannot concatenate incompatible arrays
        mismatched array dimensions
        thresholds must be one-dimensional array
        typmod array must be one-dimensional
        wrong number of array subscripts
    """,
    "22030": """
        duplicate JSON object key value
    """,
    "22033": """
        jsonpath array subscript is not a single numeric value
        jsonpath array subscript is out of bounds
    """,
    "22038": """
        single boolean result is expected
    """,
    "22039": """
        jsonpath array accessor can only be applied to an array
        jsonpath wildcard array accessor can only be applied to an array
    """,
    "2203A": """
        JSON object does not contain key
        jsonpath member accessor can only be applied to an object
    """,
    "2203C": """
        jsonpath wildcard member accessor can only be applied to an object
    """,
    "22P02": """
        invalid cidr value
        is not a valid binary digit
        is not a valid hexadecimal digit
    """,
}

#: The SQLSTATE of each sentence that is told, Cypher's own refusals (REQ-345) included.
SENTENCES = {
    line.strip(): sqlstate
    for sqlstate, lines in _RAISED_WITH.items()
    for line in lines.splitlines()
    if line.strip()
} | {RANGE_STEP_ZERO: "22023", LIST_COMPARE_TOO_DEEP: "54001"}


def raised_whole(sqlstate: str, message: str) -> bool:
    """Whether ``message``, without the value it quotes, is the sentence Provisa raises with
    ``sqlstate`` over a row."""
    return SENTENCES.get(message) == sqlstate
