# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1c9e3a-7b42-4f08-9a6e-2c8f0b4d7e15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's literal input, said on DuckDB (REQ-2167, PGWIRE CATALOG AND TYPES).

A statement in PostgreSQL's dialect may give a value as a string literal cast to its type, which
PostgreSQL reads with that type's input function. DuckDB reads some of those strings otherwise:

- an array's text form, ``'{1,2}'::int4[]`` (array_in), which DuckDB does not read at all: the
  literal is written as the array of its elements' strings, cast to the array type;
- a bytea's hex form, ``'\\xdeadbeef'::bytea`` (byteain), which DuckDB reads as one escaped byte
  and six characters: the literal is written as the bytes its hex digits name;
- an exact number cast to a numeric of no precision, ``'12345.6789'::numeric``, which DuckDB
  rounds to its default DECIMAL(18,3): the literal is cast to a decimal holding all its digits
  (``exact_inputs``, as on every other target);
- a date, timestamp or timestamptz BC, ``'4713-01-01 00:00:00 BC'::timestamp``, which DuckDB
  refuses (or, a timestamp, reads as the year AD): the literal is written in DuckDB's own spelling
  of the era, ``'4713-01-01 (BC) 00:00:00'`` (``duckdb_eras``), which DuckDB holds to 290309 BC;

and an untyped NULL a statement's own result column gives is text, as PostgreSQL resolves an
unknown-typed output column (DuckDB types it INTEGER)."""

# Requirements: REQ-2167, REQ-2171

from __future__ import annotations

import decimal
import re

import sqlglot.expressions as exp
from provisa.pgcatalog_core.array_text import NotAnArrayLiteral, array_elements
from provisa.transpiler.form_templates import decimal as decimal_type
from provisa.transpiler.form_templates import fill

#: DuckDB's widest decimal.
_MAX_PRECISION = 38
#: The digits a literal's decimal has beside its own.
_ROOM = 18
#: The room every target but Trino's gets.
ROOM = _ROOM
#: None beside its own, on Trino: Trino holds a sum or product whose exact type passes 38 digits
#: at a smaller scale (DECIMAL(38, 21) + DECIMAL(20, 1) at scale 19), where its own decimal
#: arithmetic widens a literal's type of its digits alone to the type its answer needs.
TIGHT = 0


def _as_array(elements: list) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    return exp.Array(
        expressions=[
            _as_array(e)
            if isinstance(e, list)
            else (exp.null() if e is None else exp.Literal.string(e))
            for e in elements
        ]
    )


def _exact_numeric(literal: exp.Literal, room: int = _ROOM) -> exp.DataType | None:
    try:
        value = decimal.Decimal(literal.this)
    except decimal.InvalidOperation:
        return None  # not a number: the engine's cast reports it
    if not value.is_finite():
        return None
    _, digits, exponent = value.as_tuple()
    scale = max(0, -int(exponent))
    precision = max(len(digits), scale)
    if precision > _MAX_PRECISION:
        return None  # wider than any engine decimal: left to the engine's own cast
    # Room to compute in, and not the widest: an engine cannot widen a list of DECIMAL(38,1) and
    # DECIMAL(38,3), and DuckDB refuses a product of a width that is too narrow.
    width = min(_MAX_PRECISION, precision + room)
    return decimal_type(width, scale)


def _number_of(node: exp.Expr) -> exp.Literal | None:
    """The literal of a number written with its sign or in parentheses, as ``(-7.125)::numeric``."""
    while isinstance(node, (exp.Paren, exp.Neg)):
        node = node.this
    return node if isinstance(node, exp.Literal) else None


def _fixed_length(to: exp.DataType) -> int | None:
    """The length a cast to character says: bpchar's input cuts a longer text to it, and character
    with no length is character(1). None for a type of no length."""
    if not to.is_type(exp.DataType.Type.CHAR):
        return None
    return int(to.expressions[0].this.this) if to.expressions else 1


def _exact_input(node: exp.Expr, room: int = _ROOM) -> exp.Expr:
    """A literal cast as PostgreSQL's input function reads it, where a target's cast would change
    it: a numeric of no precision keeps every digit (DECIMAL is DECIMAL(38,0) on Trino, (18,3) on
    DuckDB and (10,0) on ClickHouse), and a character(n) keeps n characters."""
    if not isinstance(node, exp.Cast):
        return node
    to = node.to
    number = _number_of(node.this)
    if number is not None and to.is_type(exp.DataType.Type.DECIMAL) and not to.expressions:
        exact = _exact_numeric(number, room)
        return node if exact is None else exp.Cast(this=node.this, to=exact)
    length = _fixed_length(to)
    if length is not None and isinstance(node.this, exp.Literal) and node.this.is_string:
        kept = exp.Literal.string(node.this.this[:length])
        return exp.Cast(this=kept, to=to)
    return node


#: Whether a statement may cast a literal to a type whose input ``_exact_input`` reads.
_SIZED_CAST = re.compile(r"(::|\bas)\s*\"?(numeric|decimal|char|character)\b", re.IGNORECASE)


def exact_inputs(said: str, tree: exp.Expr, room: int = _ROOM) -> exp.Expr:
    """``tree`` (``said`` its text) with each literal cast as PostgreSQL's input function reads it
    (REQ-2171, AN ANSWER THAT DIFFERS IS REFUSED). A statement with none is returned as given.
    ``room``: the digits a literal's decimal has beside its own (``TIGHT`` on Trino)."""
    if _SIZED_CAST.search(said) is None:  # REQ-913: walk-test, decides only the walk
        return tree
    return tree.transform(lambda node: _exact_input(node, room), copy=False)


#: A decimal literal's text: digits and a point, no exponent (an exponent's decimal can pass 38
#: digits, and is left to the engine's own reading).
_DECIMAL_TEXT = re.compile(r"\d*\.\d*", re.ASCII)
#: Whether a statement may hold a decimal literal.
_DECIMAL_MENTION = re.compile(r"\d\.|\.\d", re.ASCII)
#: The operators a decimal literal is computed in.
_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul)
#: The comparisons a decimal literal is compared in.
_COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)
#: A quotient or a remainder: ClickHouse's Decimal quotient has the dividend's scale, where
#: PostgreSQL's keeps at least 16 significant digits, so a literal under one keeps the Float64.
_QUOTIENTS = (exp.Div, exp.Mod, exp.IntDiv)


def _signed(node: exp.Expr) -> exp.Expr:
    """``node`` with the parentheses and signs around it."""
    while isinstance(node.parent, (exp.Paren, exp.Neg)):
        node = node.parent
    return node


def _computed_exactly(literal: exp.Literal) -> bool:
    """Whether ``literal`` is an operand of arithmetic or of a comparison, not under a quotient."""
    operand = _signed(literal)
    if not isinstance(operand.parent, (*_ARITHMETIC, *_COMPARISONS)):
        return False
    top = operand
    while isinstance(top.parent, (*_ARITHMETIC, exp.Paren, exp.Neg)):
        top = top.parent
    return not isinstance(top.parent, _QUOTIENTS)


def _numeric_operand(node: exp.Expr) -> exp.Expr:
    """A decimal literal in arithmetic or a comparison as the decimal of its digits (its text,
    which ClickHouse's cast reads exactly); any other node as it is."""
    if not isinstance(node, exp.Literal) or node.is_string:
        return node
    if not _DECIMAL_TEXT.fullmatch(node.this) or not _computed_exactly(node):
        return node
    exact = _exact_numeric(node)
    if exact is None:
        return node  # past 38 digits: the engine's own reading, as before
    return exp.Cast(this=exp.Literal.string(node.this), to=exact)


def numeric_operands(said: str, tree: exp.Expr) -> exp.Expr:
    """``tree`` (``said`` its text) with each decimal literal it computes or compares in written
    as the decimal of its digits, for ClickHouse (issue #429, REQ-2171): ClickHouse reads a bare
    ``0.06`` as a Float64, so ``0.06 + 0.01`` was 0.06999999999999999 and TPC-H Q6's
    ``l_discount BETWEEN 0.06 - 0.01 AND 0.06 + 0.01`` dropped every 0.07, where PostgreSQL reads
    a numeric. A literal under a quotient, in an IN list (a Float64 column's takes no Decimal),
    written with an exponent, cast, or standing alone is written as before."""
    if _DECIMAL_MENTION.search(said) is None:  # REQ-913: walk-test, decides only the walk
        return tree
    return tree.transform(_numeric_operand, copy=False)


def text_literal(node: exp.Expr) -> exp.Literal | None:
    """The text a statement writes as a literal: a string literal, or a literal cast to text
    (``'hex'::text``, ``1::text``), which names its text as plainly; None for any other value."""
    if isinstance(node, exp.Cast) and node.to.this == exp.DataType.Type.TEXT:
        return exp.Literal.string(node.this.this) if isinstance(node.this, exp.Literal) else None
    return node if isinstance(node, exp.Literal) and node.is_string else None


def values_cast(column: exp.Column) -> exp.Cast | None:
    """The cast the statement says of a column of a VALUES list it reads, by the list's first row:
    the row PostgreSQL resolves its type from, every other row fitting it. None for a column written
    in the FROM clause, the list's own rows among it: it is a column of a query outside, whatever
    its name."""
    select = column.find_ancestor(exp.Select, exp.From)
    if not isinstance(select, exp.Select) or select.args.get("joins"):
        return None
    source = select.args.get("from_")
    values = source.this if source is not None else None
    if not isinstance(values, exp.Values):
        return None
    alias = values.args.get("alias")
    names = [c.name for c in alias.columns] if alias is not None else []
    if column.name not in names:
        return None
    value = values.expressions[0].expressions[names.index(column.name)]
    return value if isinstance(value, exp.Cast) else None


def _depth(elements: list) -> int:
    """An array's dimensions, as its text form nests them: '{{a,b}}' has two."""
    inner = [_depth(e) for e in elements if isinstance(e, list)]
    return 1 + (max(inner) if inner else 0)


def _of_depth(to: exp.DataType, depth: int) -> exp.DataType:
    """``to``, an array type, of ``depth`` dimensions: PostgreSQL's text[] holds any number of
    them, an engine's list type one per nesting (a cast of a nested list to TEXT[] writes each
    sublist as a text). The dimensions ``to`` declares are dropped, as PostgreSQL ignores them:
    '{{1,2}}'::int[] and '{{1,2}}'::int[][] are both of two."""
    element = to
    while element.is_type(exp.DataType.Type.ARRAY) and element.expressions:
        element = element.expressions[0]
    typed = element.copy()
    for _ in range(depth):
        typed = exp.DataType(this=exp.DataType.Type.ARRAY, expressions=[typed], nested=True)
    return typed


def array_input(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    """An array's text form cast to an array type, ``'{1,2}'::int4[]``, as the array of its
    elements' strings cast to that type: no engine's cast reads array_in's text. Any other node
    is returned as it is."""
    if not isinstance(node, exp.Cast) or not isinstance(node.this, exp.Literal):
        return node
    literal, to = node.this, node.to
    if not literal.is_string or not to.is_type(exp.DataType.Type.ARRAY):
        return node
    try:
        elements = array_elements(literal.this)
    except NotAnArrayLiteral:
        return node  # not an array's text form: the engine's cast reports it
    return exp.Cast(this=_as_array(elements), to=_of_depth(to, _depth(elements)))


def array_inputs(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each array's text form cast to an array type written as its elements
    (``array_input``), in place."""
    return tree.transform(array_input, copy=False)


#: PostgreSQL's text of a date or timestamp BC, as the functions measure writes it: the date, then
#: anything (a clock, an offset), then the era.
_BC = re.compile(r"(?P<day>[0-9]{4,}-[0-9]{2}-[0-9]{2})(?P<rest>.*) BC")
#: The types whose input reads an era.
_DATED = (
    exp.DataType.Type.DATE,
    exp.DataType.Type.TIMESTAMP,
    exp.DataType.Type.TIMESTAMPNTZ,  # DuckDB's TIMESTAMP, as its tree reads it
    exp.DataType.Type.TIMESTAMPTZ,
)


def duckdb_era(text: str) -> str:
    """PostgreSQL's text of a date or timestamp BC in DuckDB's spelling, the era after the date:
    ``4713-01-01 (BC) 00:00:00+00``; any other text as it is."""
    bc = _BC.fullmatch(text)
    return text if bc is None else f"{bc['day']} (BC){bc['rest']}"


def duckdb_eras(node: exp.Expr) -> exp.Expr:
    """A date, timestamp or timestamptz literal BC in DuckDB's spelling (``duckdb_era``), for
    ``tree.transform`` of DuckDB's tree: after the forms that read a literal's text as
    PostgreSQL writes it (a range's bound) have read it. And ``DATE_PART('year', v)``, which
    counts 1 BC as year 0 on DuckDB, as PostgreSQL counts it (-1), as EXTRACT is
    (semantic_dialect)."""
    if isinstance(node, exp.Anonymous) and node.name.upper() == "DATE_PART":
        return _year_of_era(node)
    if not isinstance(node, exp.Cast) or not isinstance(node.this, exp.Literal):
        return node
    literal, to = node.this, node.to
    if not literal.is_string or not to.is_type(*_DATED):
        return node
    era = duckdb_era(literal.this)
    if era != literal.this:
        node.set("this", exp.Literal.string(era))  # a TRY_CAST stays one
    return node


def duckdb_year_of_era(value: str) -> str:
    """PostgreSQL's year of the DuckDB value ``value`` (its SQL): DuckDB counts year 0 as 1 BC, as
    Trino does (``semantic_dialect._trino_extract_year``, REQ-2236), so a date or timestamp's year
    <= 0 reads one lower (PostgreSQL's 4713 BC is -4713 where DuckDB says -4712). An interval's
    years have no era:
    -5 months is 0 years on both, so an interval's YEAR is its own (typeof is the bound type, one
    value for the statement). The correction reads YEAR(value), which parses back as exp.Year, so
    SQL generated again is not corrected a second time. A timestamptz's YEAR is ICU's year of its
    era, 4713 of 4713 BC, whose text marks the era ``(BC)``: that year is negated. The era is read
    from the text, which every type DuckDB writes YEAR of has (date_part('era') binds no interval)."""
    # REQ-913: writer the DuckDB generator's EXTRACT transform writes this once at emission
    year = f"YEAR({value})"
    # REQ-913: writer the DuckDB generator's EXTRACT transform writes this once at emission
    return (
        f"CASE WHEN {year} <= 0 AND TYPEOF({value}) <> 'INTERVAL' THEN {year} - 1 "
        f"WHEN CAST({value} AS VARCHAR) LIKE '% (BC)%' THEN -{year} ELSE {year} END"
    )


def _year_of_era(node: exp.Anonymous) -> exp.Expr:
    part = node.expressions[0] if node.expressions else None
    while isinstance(part, exp.Cast):
        part = part.this
    if not isinstance(part, exp.Literal) or part.name.lower() != "year":
        return node
    # Its value's literal in DuckDB's spelling first: the CASE that replaces the call is not
    # visited again.
    value = node.expressions[1].transform(duckdb_eras)
    return fill(
        "CASE WHEN YEAR(__v) <= 0 AND TYPEOF(__v) <> 'INTERVAL' THEN YEAR(__v) - 1 "
        "WHEN CAST(__v AS VARCHAR) LIKE '% (BC)%' THEN -YEAR(__v) ELSE YEAR(__v) END",
        v=value,
        dialect="duckdb",
    )


def literal_input(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]
    if not isinstance(node, exp.Cast) or not isinstance(node.this, exp.Literal):
        return node
    literal, to = node.this, node.to
    written = array_input(node)
    if written is not node:
        return written
    if (
        literal.is_string
        and to.is_type(exp.DataType.Type.VARBINARY)
        and literal.this.startswith("\\x")
    ):
        digits = literal.this[2:]
        if len(digits) % 2 or any(c not in "0123456789abcdefABCDEF" for c in digits):
            return node  # not hex: the engine's cast reports it
        return exp.Unhex(this=exp.Literal.string(digits))
    if to.is_type(exp.DataType.Type.DECIMAL) and not to.expressions:
        exact = _exact_numeric(literal)
        if exact is not None:
            return exp.Cast(this=literal, to=exact)
    return node


def postgres_literals_tree(tree: exp.Expr) -> exp.Expr:
    """``tree`` with its literal input and untyped NULL result columns written so DuckDB reads
    them as PostgreSQL does, in place."""
    tree = tree.transform(literal_input, copy=False)
    if isinstance(tree, exp.Select):
        for select in tree.selects:
            target = select.this if isinstance(select, exp.Alias) else select
            if isinstance(target, exp.Null):
                target.replace(exp.cast(exp.null(), exp.DataType.Type.TEXT))
    return tree


#: An edit of a statement's text: the characters ``start`` to ``end`` (exclusive) and their
#: replacement.
TextEdit = tuple[int, int, str]


def text_span(node: exp.Literal | exp.Identifier) -> tuple[int, int]:
    """Where a parsed literal or name is in the text it was parsed from: its first character and
    the one after its last, as sqlglot's parser records them."""
    return node.meta["start"], node.meta["end"] + 1


def pg_string(text: str) -> str:
    """``text`` as a PostgreSQL string literal (standard_conforming_strings: a backslash is
    itself)."""
    return "'" + text.replace("'", "''") + "'"


def spliced(sql: str, edits: list[TextEdit]) -> str:
    """``sql`` with each edit made. A step that changes a few literals edits the statement's text
    rather than write the parsed statement again, which would lose what a parse keeps in a node's
    meta (to_char's template, pg_syntax)."""
    for start, end, text in sorted(edits, reverse=True):
        sql = sql[:start] + text + sql[end:]
    return sql
