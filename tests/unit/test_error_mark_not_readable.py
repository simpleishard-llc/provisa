# Copyright (c) 2026 Kenneth Stott
# Canary: 9c47e1b0-6d3f-4a82-b5e6-20f8d17a3c94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is told of an error under the mark Provisa's forms raise with: a sentence Provisa raises,
under an SQLSTATE it raises with, or the condition's name."""

# Requirements: REQ-2087, REQ-2167, REQ-2236

from __future__ import annotations

import ast
import re
from pathlib import Path

import duckdb
import pytest
import sqlglot

from provisa.core import pg_error
from provisa.core.cypher_refusal import arithmetic_refusal, conversion_refusal
from provisa.core.pg_error import END, MARK, raised_text
from provisa.executor.drivers.duckdb_arrow import answered_batches
from provisa.executor.errors import FederationError
from provisa.security.source_errors import (
    SourceBatches,
    _words_of,
    postgres_code,
    postgres_said,
    source_errors,
    told,
)
from provisa.transpiler.bind_style import DOLLAR, BoundStatement
from provisa.transpiler.transpile import lowered_statement

_READS = BoundStatement(
    "SELECT a FROM t", (), None, lowered=sqlglot.parse_one("SELECT a FROM t"), of_a_role=True
)


def _writes(sqlstate: str) -> BoundStatement:
    """A statement of a form that raises ``sqlstate`` under the mark by a cast of a value: where
    its engine quotes the value, the mark is Provisa's only because the statement writes it."""
    sql = f"SELECT CAST(CAST('{MARK} {sqlstate}: ' || a || '{END}' AS INTEGER) AS TEXT) FROM t"
    return BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql), of_a_role=True)


def _fails(sqlstate: str) -> BoundStatement:
    """A statement of a form that raises ``sqlstate`` under the mark by Trino's fail: every form of
    Provisa's on Trino writes the mark in the statement, so a raise of one that does not is not
    Provisa's."""
    sql = f"SELECT fail('{MARK} {sqlstate}: ' || a || '{END}') FROM t"
    return BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql), of_a_role=True)


def _said(exc: Exception, statement: BoundStatement = _READS) -> tuple[str | None, str]:
    """The SQLSTATE and the whole text of ``exc`` as it is told."""
    err = told(exc, statement)
    return getattr(err, "sqlstate", None), f"{err}{err!r}{err.args}"


#: What is written round the value v, as (SQLSTATE, message).
_ROUND_A_VALUE = [
    ("22000", "{v}"),
    ("22P02", "invalid input syntax for type {v}"),
    ("22003", "value out of range for type {v}"),
    ("22P02", "invalid input value for enum {v}"),
    ("22023", 'invalid value for parameter "start": "{v}'),
    ("22023", "cannot call {v} on a scalar"),
    ("22023", "{v}() does not support the option"),
    ("0A000", "{v} does not read this value"),
    ("0A000", "{v}() has no form on duckdb"),
    ("0A000", "extract() of {v} has no form on duckdb"),
    ("0A000", "extract() has no form on {v}"),
    ("42804", "TypeError (InvalidArgumentType): {v} takes numbers"),
    ("XX000", "{v}"),
]


@pytest.mark.parametrize(("sqlstate", "message"), _ROUND_A_VALUE)
@pytest.mark.parametrize("held", ["zqsecret", "4111222"])
def test_a_message_round_a_value_is_its_condition(sqlstate, message, held):
    marked = raised_text(sqlstate, message.format(v=held))
    for raised, statement in (
        (duckdb.InvalidInputException(f"Invalid Input Error: {marked}"), _READS),
        (
            duckdb.ConversionException(
                f"Conversion Error: Could not convert string '{marked}' to INT32"
            ),
            _writes(sqlstate),
        ),
        (FederationError("USER_ERROR", "GENERIC_USER_ERROR", marked, "q"), _fails(sqlstate)),
    ):
        code, said = _said(raised, statement)
        assert held not in said
        assert code == sqlstate
    fields = {b"C": "22P02", b"M": f'invalid input syntax for type integer: "{marked}"'}
    assert held not in postgres_said(fields, _READS)
    assert held not in postgres_said(fields, _writes(sqlstate))


@pytest.mark.parametrize("state", ["ZQSEC", "41112"])
def test_an_sqlstate_provisa_does_not_raise_is_not_told(state):
    marked = f"{MARK} {state}: division by zero{END}"
    code, said = _said(duckdb.InvalidInputException(f"Invalid Input Error: {marked}"))
    assert code != state and state not in said
    fields = {b"C": "22P02", b"M": f'invalid input syntax for type integer: "{marked}"'}
    for statement in (_READS, _writes(state)):
        assert postgres_code(fields, statement) == "22P02"
        assert state not in postgres_said(fields, statement)

    def reader():
        raise OSError(f"Invalid Input Error: {marked}")
        yield

    with pytest.raises(pg_error.PostgresError) as raised:
        next(SourceBatches(answered_batches(reader()), _READS))
    assert raised.value.sqlstate == "XX000"
    assert state not in f"{raised.value}{raised.value!r}"


@pytest.mark.parametrize(
    "message",
    [
        "TypeError (InvalidArgumentValue): toInteger() takes no list or list; it converts a number,"
        " a string or a boolean",
        "TypeError (InvalidArgumentValue): toInteger() takes no map or list; it converts a number,"
        " a string or a boolean",
        "TypeError (InvalidArgumentValue): tOiNteger() takes no list; it converts a number, a"
        " string or a boolean",
    ],
)
def test_a_refusal_provisa_does_not_write_is_not_told(message):
    marked = raised_text("42804", message)
    _, said = _said(duckdb.InvalidInputException(f"Invalid Input Error: {marked}"))
    assert "InvalidArgumentValue" not in said


@pytest.mark.parametrize(
    "value",
    [
        "CAST('{MARK} 22000: ' || x || '{END}' AS int)",
        "error('{MARK} 22000: ' || x || '{END}')",
        "error('{MARK} ' || upper(substr(x, 1, 5)) || ': division by zero{END}')",
        "error('{MARK} 0A000: ' || x || ' does not read this value{END}')",
    ],
)
def test_an_engines_error_under_the_mark_has_no_value(value):
    statement = lowered_statement(
        f"SELECT {value.format(MARK=MARK, END=END)} FROM t", "duckdb", generated=False
    ).bound(DOLLAR, [])
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE t AS SELECT 'zqsecret' AS x")
        with pytest.raises(duckdb.Error) as raised:
            with source_errors(statement):
                connection.execute(statement.text).fetchall()
    said = f"{raised.value}{raised.value!r}{getattr(raised.value, 'sqlstate', '')}".lower()
    assert "zqsec" not in said


@pytest.mark.parametrize(
    "call",
    [
        "public.error({m})",
        "public.provisa_raise({m})",
        "f({m})",
        "fail({m})",
        "throwIf(1, {m})",
        "error({m})",
    ],
)
def test_a_function_given_the_mark_can_read_a_row(call):
    """On PostgreSQL, whose forms raise with a function of Provisa's own name alone."""
    sql = f"SELECT {call.format(m=f"'{MARK} 22000: x{END}'")}"
    statement = BoundStatement(sql, (), None, lowered=sqlglot.parse_one(sql, read="postgres"))
    raised = type("DataError", (Exception,), {"__module__": "psycopg.errors", "sqlstate": "22P02"})
    _, said = _said(raised('invalid input syntax for type integer: "zqsecret"'), statement)
    assert "zqsecret" not in said


# -- every sentence Provisa raises ----------------------------------------------------------------

_ROOT = Path(pg_error.__file__).parents[1]
_HOLE = "\u25a1"
_STATE = re.compile(r"(?=.*\d)[0-9A-Z]{5}")
#: A form's raise of one text, its SQLSTATE first (``e.raises``'s second argument).
_STATE_AND_MESSAGE = re.compile(r"(?P<state>(?=[0-9A-Z]{0,4}\d)[0-9A-Z]{5}): (?P<message>.+ .+)")
_SQL_LITERAL = re.compile(r"('(?:[^']|'')*')")
_SIZE = re.compile(r"(?<=\w)\(-?\d+(?:, ?-?\d+)?\)")
#: A sentence of plain words: one with a number or a sign in it is told by its condition.
_PLAIN = re.compile(r"(?:[A-Za-z_][\w'-]*(?:\[\]|\(\))?(?:, | |/|\.|; |$))+")


#: A refusal by name (REQ-2236).
_BY_NAME = re.compile(r"\w+(?:\(\)(?: of [\w ]+)? has no form on [a-z]+| does not read this value)")


#: A sentence raised alike of several types, functions or operators, each named in it.
_NAMES_ITS_OWN = re.compile(
    r".* (?:for|to|match) type .*|malformed \w+ literal|cannot [A-Z]+ bit strings .*"
    r"|argument of \w+ must be greater than zero|invalid [A-Z]+ type modifier"
    r"|(?:OID|bigint|date|integer|interval|money|pg_lsn|smallint|timestamp) out of range"
)


def _text(node: ast.AST) -> str:
    """The constant text of ``node``, a hole for what it computes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_text(value) for value in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left) + _text(node.right)
    return _HOLE


def _message(text: str) -> str:
    """``text``, a message or the SQL expression of one, as the message it makes."""
    if not text.lstrip().startswith("'"):
        return text
    pieces = [
        piece[1:-1].replace("''", "'")
        if len(piece) > 1 and piece[0] == piece[-1] == "'"
        else _HOLE
        if piece.strip(" |")
        else ""
        for piece in _SQL_LITERAL.split(text)
    ]
    return "".join(pieces)


def _raised_in_the_source() -> set[tuple[str, str]]:
    """Each (SQLSTATE, message) written side by side in a call or a table of the modules that hold
    Provisa's forms, macros and functions, or in one text as a form's raise takes it
    (``'2201G: count must be greater than zero'``, pg_forms_geometric's width_bucket: run
    52054943529 told its 2201G as XX000)."""
    found = set()
    for of in ("transpiler", "federation", "core", "pgwire"):
        for path in sorted((_ROOT / of).rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    joined = _STATE_AND_MESSAGE.fullmatch(node.value)
                    if joined is not None:
                        found.add((joined["state"], _message(joined["message"]).strip()))
                    continue
                if isinstance(node, ast.Call):
                    beside = node.args
                elif isinstance(node, ast.Tuple):
                    beside = node.elts
                else:
                    continue
                for state, message in zip(beside, beside[1:]):
                    if isinstance(state, ast.Constant) and isinstance(state.value, str):
                        if _STATE.fullmatch(state.value) and " " in _text(message):
                            found.add((state.value, _message(_text(message)).strip()))
    return found


def test_every_sentence_provisa_raises_over_a_row_is_told():
    """A form added with a sentence of its own adds it to ``raised_sentences``. One that names a
    type or a function is told by its condition."""
    missing = []
    for sqlstate, message in sorted(_raised_in_the_source()):
        by_name = _BY_NAME.fullmatch(message) is not None
        if sqlstate[:2] not in ("21", "22") and not by_name:
            continue
        opened, closed = message.find('"'), message.rfind('"')
        if opened != -1:
            message = f"{message[:opened].rstrip(' :')} {message[closed + 1 :].strip()}".strip()
        message = _SIZE.sub("", message)
        if _HOLE in message or "{" in message or not (by_name or _PLAIN.fullmatch(message)):
            continue
        raised = duckdb.InvalidInputException(
            f"Invalid Input Error: {raised_text(sqlstate, message)}"
        )
        err = told(raised, _READS)
        words = _words_of(sqlstate) if by_name or _NAMES_ITS_OWN.fullmatch(message) else message
        if (getattr(err, "sqlstate"), str(err)) != (sqlstate, words):
            missing.append((sqlstate, message, str(err)))
    assert not missing


def test_a_sentence_is_told_under_its_own_sqlstate_alone():
    from provisa.security.raised_sentences import SENTENCES, STATES

    assert set(SENTENCES.values()) <= STATES
    assert not [message for message in SENTENCES if _NAMES_ITS_OWN.fullmatch(message)]
    for message, own in SENTENCES.items():
        for sqlstate in STATES:
            marked = raised_text(sqlstate, message)
            err = told(duckdb.InvalidInputException(f"Invalid Input Error: {marked}"), _READS)
            words = message if sqlstate == own else _words_of(sqlstate)
            assert (getattr(err, "sqlstate"), str(err)) == (sqlstate, words)
            fields = {b"C": sqlstate, b"M": marked, b"R": "exec_stmt_raise"}
            assert postgres_said(fields, _writes(sqlstate)) == words


def test_every_sqlstate_provisa_raises_with_is_told():
    from provisa.security.raised_sentences import STATES

    states = {sqlstate for sqlstate, _ in _raised_in_the_source()}
    assert len(states) > 40
    assert states <= STATES


@pytest.mark.parametrize(
    ("sqlstate", "message"),
    [
        ("22023", "cannot call jsonb_object_keys on a scalar"),
        ("22023", "argument of json_populate_recordset must be an array of objects"),
        ("22023", "cannot cast jsonb array to type integer"),
        ("22003", 'value "9" is out of range for type double precision'),
        ("22001", "value too long for type character varying(5)"),
        ("22P02", 'invalid input syntax for type macaddr8: "x"'),
        ("22P02", "invalid input syntax for type integer[][][]"),
        ("22003", "integer out of range"),
        ("22P02", 'malformed array literal: "x"'),
        ("22026", "cannot XOR bit strings of different sizes"),
        ("0A000", "make_date does not read this value"),
        ("0A000", "age() of an infinite value has no form on duckdb"),
        ("0A000", "bit() of a length past 1000000 has no form on clickhouse"),
        ("0A000", "bpchar() of a length past 10485760 has no form on clickhouse"),
        (
            "0A000",
            "substring() of a first group that may take no part in the match has no form on"
            " clickhouse",
        ),
        ("0A000", "numeric_in() of NaN or infinity has no form on trino"),
        ("0A000", "sha256() has no form on duckdb (no crypto extension)"),
        ("42804", conversion_refusal("toInteger", "list or map")),
        ("42804", arithmetic_refusal("*")),
    ],
)
def test_a_sentence_that_names_a_type_or_a_function_is_told_by_its_condition(sqlstate, message):
    marked = raised_text(sqlstate, message)
    for raised, statement in (
        (duckdb.InvalidInputException(f"Invalid Input Error: {marked}"), _READS),
        (FederationError("USER_ERROR", "GENERIC_USER_ERROR", marked, "q"), _fails(sqlstate)),
    ):
        err = told(raised, statement)
        said = str(getattr(err, "message", err))
        assert (getattr(err, "sqlstate"), said) == (sqlstate, _words_of(sqlstate))
    fields = {b"C": "22P02", b"M": f'invalid input syntax for type integer: "{marked}"'}
    statement = _writes(sqlstate)
    said = (postgres_code(fields, statement), postgres_said(fields, statement))
    assert said == (sqlstate, _words_of(sqlstate))


@pytest.mark.parametrize(
    "message",
    [
        "'invalid input syntax for type integer' || repeat('[]', ascii(x))",
        "'value too long for type character varying(' || ascii(x) || ')'",
        "'invalid input syntax for type ' || CASE x WHEN 'a' THEN 'date' ELSE 'uuid' END",
        "'cannot call ' || CASE x WHEN 'a' THEN 'jsonb_each' ELSE 'abs' END || ' on a scalar'",
        "CASE x WHEN 'a' THEN 'abs' ELSE 'age' END || '() has no form on duckdb'",
        "'TypeError (InvalidArgumentType): ' || CASE x WHEN 'a' THEN '+' ELSE '-' END"
        " || ' takes numbers'",
        "'division by zero' || repeat(' ', ascii(x)) || '\"' || x || '\"'",
    ],
)
@pytest.mark.parametrize("sqlstate", ["22P02", "22023", "0A000", "42804", "22012"])
@pytest.mark.parametrize("raised_by", ["CAST({m} AS int)", "error({m})"])
def test_two_values_are_told_alike_in_a_sentence_built_of_them(message, sqlstate, raised_by):
    marked = raised_by.format(m=f"'{MARK} {sqlstate}: ' || {message} || '{END}'")
    statement = lowered_statement(f"SELECT {marked} FROM t", "duckdb", generated=False).bound(
        DOLLAR, []
    )
    answers = set()
    for held in ("a", "b"):
        with duckdb.connect() as connection:
            connection.execute("CREATE TABLE t AS SELECT $1 AS x", [held])
            with pytest.raises(duckdb.Error) as raised:
                with source_errors(statement):
                    connection.execute(statement.text).fetchall()
        err = raised.value
        answers.add((getattr(err, "sqlstate"), str(err), repr(err.args)))
    assert len(answers) == 1
    assert next(iter(answers))[0] == sqlstate
