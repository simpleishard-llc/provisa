# Copyright (c) 2026 Kenneth Stott
# Canary: 9a585276-f6c2-4923-883a-1ad8c38c39f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Provisa's sqlglot parsers: each a subclass of sqlglot's, its readings overrides (REQ-2242).

Provisa never replaces a method of sqlglot's own classes. What PostgreSQL reads that sqlglot's
parser misreads (provisa.transpiler.pg_syntax, semantic_dialect) is read by these subclasses'
overrides, and provisa.transpiler.dialects names them as the parsers of Provisa's dialects.

This module is plain Python, run as it is on sqlglot's plain build. It is also the module
scripts/build_sqlglot_compiled.py compiles with sqlglot's own modules in one mypyc build, so that
on sqlglot's compiled build (sqlglot[c]) these classes are compiled subclasses of its compiled
parsers: a compiled parser refuses an interpreted subclass, and ignores a method assigned to it.
So it holds only classes and their overrides; what an override reads is a function of pg_syntax or
semantic_dialect, which stay interpreted.

An override keeps the type sqlglot declares for the method it overrides: a compiled caller refuses
any other (``_parse_interval_span`` returns sqlglot's Interval, and the reading PostgreSQL gives
the text is swapped in by ``_parse_column_ops``, pg_syntax.INTERVAL_READ_AS)."""

# Requirements: REQ-2242, REQ-2167, REQ-2171, REQ-2204, REQ-423, REQ-2050

from __future__ import annotations

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres as _Postgres
from sqlglot.parsers.duckdb import DuckDBParser
from sqlglot.parsers.materialize import MaterializeParser
from sqlglot.parsers.oracle import OracleParser
from sqlglot.parsers.postgres import PostgresParser
from sqlglot.parsers.redshift import RedshiftParser
from sqlglot.parsers.risingwave import RisingWaveParser
from sqlglot.tokenizer_core import TokenizerCore
from sqlglot.tokens import TokenType

from provisa.transpiler import oracle_dialect, pg_syntax
from provisa.transpiler.semantic_dialect import containment_after
from provisa.transpiler.sqlglot_nodes import NegativeInnerProduct

#: describe(...) and overlaps(...) are calls, as PostgreSQL reads them: sqlglot takes DESCRIBE for
#: its statement in every position, so provisa.describe(sql) (REQ-1008, REQ-2090) read as a table.
_CALL_TOKENS = {TokenType.OVERLAPS, TokenType.DESCRIBE}


def _interval_span(this: exp.Expr, span: exp.Interval) -> exp.Interval:
    """sqlglot's ``span`` of ``this``, marked with PostgreSQL's reading of its text."""
    text = this.name if this is not None and this.is_string else None
    read_as = pg_syntax.interval_read_as(text, span)
    if read_as is not None:
        span.meta[pg_syntax.INTERVAL_READ_AS] = read_as
    return span


class ProvisaPostgresParser(PostgresParser):
    """PostgreSQL as PostgreSQL reads it (pg_syntax, semantic_dialect's containment)."""

    FUNC_TOKENS = PostgresParser.FUNC_TOKENS | _CALL_TOKENS

    def _parse_types(
        self,
        check_func: bool = False,
        schema: bool = False,
        allow_identifiers: bool = True,
        with_collation: bool = False,
    ) -> exp.Expr | None:
        read = super()._parse_types(check_func, schema, allow_identifiers, with_collation)
        return pg_syntax.types_read(self, read)

    def _parse_column_ops(self, this: exp.Expr | None) -> exp.Expr | None:
        return pg_syntax.column_ops_read(super()._parse_column_ops(pg_syntax.intervals_read(this)))

    def _parse_interval_span(
        self, this: exp.Expr, parse_function_unit: bool = True
    ) -> exp.Interval:
        return _interval_span(this, super()._parse_interval_span(this, parse_function_unit))

    def _parse_bitwise(self) -> exp.Expr | None:
        this = self._parse_contained()
        while pg_syntax.inner_product_after(self):
            this = self.expression(
                NegativeInnerProduct(this=this, expression=self._parse_contained())
            )
        return this

    def _parse_contained(self) -> exp.Expr | None:
        this = super()._parse_bitwise()
        while (operator := containment_after(self)) is not None:
            this = self.expression(operator(this=this, expression=super()._parse_bitwise()))
        return this

    def _parse_alias(self, this: exp.Expr | None, explicit: bool = False) -> exp.Expr | None:
        label = pg_syntax.keyword_label(self, this)
        return label if label is not None else super()._parse_alias(this, explicit)

    def _normalize_collate(self, collate: exp.Collate) -> None:  # REQ-2204
        collate.set("expression", pg_syntax.collation_name(collate.expression))


class ProvisaRedshiftParser(RedshiftParser):
    """Redshift's parser with PostgreSQL's readings, as its PostgreSQL base reads them."""

    FUNC_TOKENS = RedshiftParser.FUNC_TOKENS | _CALL_TOKENS

    def _parse_types(
        self,
        check_func: bool = False,
        schema: bool = False,
        allow_identifiers: bool = True,
        with_collation: bool = False,
    ) -> exp.Expr | None:
        read = super()._parse_types(check_func, schema, allow_identifiers, with_collation)
        return pg_syntax.types_read(self, read)

    def _parse_column_ops(self, this: exp.Expr | None) -> exp.Expr | None:
        return pg_syntax.column_ops_read(super()._parse_column_ops(pg_syntax.intervals_read(this)))

    def _parse_interval_span(
        self, this: exp.Expr, parse_function_unit: bool = True
    ) -> exp.Interval:
        return _interval_span(this, super()._parse_interval_span(this, parse_function_unit))

    def _parse_bitwise(self) -> exp.Expr | None:
        this = self._parse_contained()
        while pg_syntax.inner_product_after(self):
            this = self.expression(
                NegativeInnerProduct(this=this, expression=self._parse_contained())
            )
        return this

    def _parse_contained(self) -> exp.Expr | None:
        this = super()._parse_bitwise()
        while (operator := containment_after(self)) is not None:
            this = self.expression(operator(this=this, expression=super()._parse_bitwise()))
        return this

    def _parse_alias(self, this: exp.Expr | None, explicit: bool = False) -> exp.Expr | None:
        label = pg_syntax.keyword_label(self, this)
        return label if label is not None else super()._parse_alias(this, explicit)

    def _normalize_collate(self, collate: exp.Collate) -> None:  # REQ-2204
        collate.set("expression", pg_syntax.collation_name(collate.expression))


class ProvisaMaterializeParser(MaterializeParser):
    """Materialize's parser with PostgreSQL's readings, as its PostgreSQL base reads them."""

    FUNC_TOKENS = MaterializeParser.FUNC_TOKENS | _CALL_TOKENS

    def _parse_types(
        self,
        check_func: bool = False,
        schema: bool = False,
        allow_identifiers: bool = True,
        with_collation: bool = False,
    ) -> exp.Expr | None:
        read = super()._parse_types(check_func, schema, allow_identifiers, with_collation)
        return pg_syntax.types_read(self, read)

    def _parse_column_ops(self, this: exp.Expr | None) -> exp.Expr | None:
        return pg_syntax.column_ops_read(super()._parse_column_ops(pg_syntax.intervals_read(this)))

    def _parse_interval_span(
        self, this: exp.Expr, parse_function_unit: bool = True
    ) -> exp.Interval:
        return _interval_span(this, super()._parse_interval_span(this, parse_function_unit))

    def _parse_bitwise(self) -> exp.Expr | None:
        this = self._parse_contained()
        while pg_syntax.inner_product_after(self):
            this = self.expression(
                NegativeInnerProduct(this=this, expression=self._parse_contained())
            )
        return this

    def _parse_contained(self) -> exp.Expr | None:
        this = super()._parse_bitwise()
        while (operator := containment_after(self)) is not None:
            this = self.expression(operator(this=this, expression=super()._parse_bitwise()))
        return this

    def _parse_alias(self, this: exp.Expr | None, explicit: bool = False) -> exp.Expr | None:
        label = pg_syntax.keyword_label(self, this)
        return label if label is not None else super()._parse_alias(this, explicit)

    def _normalize_collate(self, collate: exp.Collate) -> None:  # REQ-2204
        collate.set("expression", pg_syntax.collation_name(collate.expression))


class ProvisaRisingWaveParser(RisingWaveParser):
    """RisingWave's parser with PostgreSQL's readings, as its PostgreSQL base reads them."""

    FUNC_TOKENS = RisingWaveParser.FUNC_TOKENS | _CALL_TOKENS

    def _parse_types(
        self,
        check_func: bool = False,
        schema: bool = False,
        allow_identifiers: bool = True,
        with_collation: bool = False,
    ) -> exp.Expr | None:
        read = super()._parse_types(check_func, schema, allow_identifiers, with_collation)
        return pg_syntax.types_read(self, read)

    def _parse_column_ops(self, this: exp.Expr | None) -> exp.Expr | None:
        return pg_syntax.column_ops_read(super()._parse_column_ops(pg_syntax.intervals_read(this)))

    def _parse_interval_span(
        self, this: exp.Expr, parse_function_unit: bool = True
    ) -> exp.Interval:
        return _interval_span(this, super()._parse_interval_span(this, parse_function_unit))

    def _parse_bitwise(self) -> exp.Expr | None:
        this = self._parse_contained()
        while pg_syntax.inner_product_after(self):
            this = self.expression(
                NegativeInnerProduct(this=this, expression=self._parse_contained())
            )
        return this

    def _parse_contained(self) -> exp.Expr | None:
        this = super()._parse_bitwise()
        while (operator := containment_after(self)) is not None:
            this = self.expression(operator(this=this, expression=super()._parse_bitwise()))
        return this

    def _parse_alias(self, this: exp.Expr | None, explicit: bool = False) -> exp.Expr | None:
        label = pg_syntax.keyword_label(self, this)
        return label if label is not None else super()._parse_alias(this, explicit)

    def _normalize_collate(self, collate: exp.Collate) -> None:  # REQ-2204
        collate.set("expression", pg_syntax.collation_name(collate.expression))


class ProvisaDuckDBParser(DuckDBParser):
    """DuckDB's parser with its inet extension's ``<<=`` and ``>>=`` (REQ-2171), and an interval's
    text read whole (REQ-2167, REQ-913): sqlglot keeps its first amount only ('3 days 04:05:06' as
    3 days), and a DuckDB statement is run as written from its tree. DuckDB's interval input reads
    the text as PostgreSQL's does (pg_syntax.interval_read_as)."""

    def _parse_column_ops(self, this: exp.Expr | None) -> exp.Expr | None:
        return super()._parse_column_ops(pg_syntax.intervals_read(this))

    def _parse_interval_span(
        self, this: exp.Expr, parse_function_unit: bool = True
    ) -> exp.Interval:
        return _interval_span(this, super()._parse_interval_span(this, parse_function_unit))

    def _parse_bitwise(self) -> exp.Expr | None:
        this = super()._parse_bitwise()
        while (operator := containment_after(self)) is not None:
            this = self.expression(operator(this=this, expression=super()._parse_bitwise()))
        return this


class ProvisaOracleParser(OracleParser):
    """Oracle's parser, a TIMESTAMP literal with a zone read as a zoned timestamp (REQ-2050,
    oracle_dialect.timestamp_literal)."""

    TYPE_LITERAL_PARSERS = {
        **OracleParser.TYPE_LITERAL_PARSERS,
        exp.DType.TIMESTAMP: oracle_dialect.timestamp_literal,
    }


class ProvisaPostgresTokenizerCore(TokenizerCore):
    """sqlglot's tokenizer core, a ``$`` before a digit read as a placeholder's (REQ-913).

    A dollar quote's tag follows an unquoted identifier's rules, so it never starts with a digit:
    PostgreSQL reads ``$1,$2`` as two placeholders. sqlglot reads past the digit to the next ``$``
    for a tag (``1,``) and takes the rest for a dollar quote."""

    def _scan_string(self, start: str) -> bool:
        if start == "$" and "0" <= self._peek <= "9":
            self._add(TokenType.PARAMETER)
            return True
        return super()._scan_string(start)


class ProvisaPostgresTokenizer(_Postgres.Tokenizer):  # type: ignore[name-defined,misc]
    """PostgreSQL's tokenizer on :class:`ProvisaPostgresTokenizerCore`."""

    def _init_core(self) -> TokenizerCore:
        # sqlglot's Tokenizer._init_core, the core built as Provisa's subclass.
        return ProvisaPostgresTokenizerCore(
            single_tokens=self.SINGLE_TOKENS,
            keywords=self.KEYWORDS,
            quotes=self._QUOTES,
            format_strings=self._FORMAT_STRINGS,
            identifiers=self._IDENTIFIERS,
            comments=self._COMMENTS,
            string_escapes=self._STRING_ESCAPES,
            byte_string_escapes=self._BYTE_STRING_ESCAPES,
            identifier_escapes=self._IDENTIFIER_ESCAPES,
            commands=self.COMMANDS,
            command_prefix_tokens=self.COMMAND_PREFIX_TOKENS,
            nested_comments=self.NESTED_COMMENTS,
            dash_comment_requires_boundary=self.DASH_COMMENT_REQUIRES_BOUNDARY,
            comments_terminate_at_newline_only=self.COMMENTS_TERMINATE_AT_NEWLINE_ONLY,
            hint_start=self.HINT_START,
            tokens_preceding_hint=self.TOKENS_PRECEDING_HINT,
            has_bit_strings=bool(self.BIT_STRINGS),
            has_hex_strings=bool(self.HEX_STRINGS),
            numeric_literals=self.NUMERIC_LITERALS,
            var_single_tokens=self.VAR_SINGLE_TOKENS,
            string_escapes_allowed_in_raw_strings=self.STRING_ESCAPES_ALLOWED_IN_RAW_STRINGS,
            heredoc_tag_is_identifier=self.HEREDOC_TAG_IS_IDENTIFIER,
            heredoc_string_alternative=self.HEREDOC_STRING_ALTERNATIVE,
            keyword_trie=self._KEYWORD_TRIE,
            numbers_can_be_underscore_separated=self.dialect.NUMBERS_CAN_BE_UNDERSCORE_SEPARATED,
            numbers_can_have_decimals=self.NUMBERS_CAN_HAVE_DECIMALS,
            identifiers_can_start_with_digit=self.dialect.IDENTIFIERS_CAN_START_WITH_DIGIT,
            unescaped_sequences=self.dialect.UNESCAPED_SEQUENCES,
            numeric_escapes=self.NUMERIC_ESCAPES,
            drop_unknown_escapes=self.DROP_UNKNOWN_ESCAPES,
            numeric_escapes_are_bytes=self.NUMERIC_ESCAPES_ARE_BYTES,
            byte_strings_are_bytes=self.dialect.BYTE_STRING_IS_BYTES_TYPE,
            lone_surrogate_replacement=self.LONE_SURROGATE_REPLACEMENT,
        )


# The parsers of Provisa's PostgreSQL variants, each differing only in its FUNCTIONS table, which
# the variant's own module sets (a class attribute set from Python is read by compiled code):
# compiled subclasses here, as no interpreted subclass of a compiled parser is allowed.


class PostgresAsWrittenParser(ProvisaPostgresParser):
    """provisa.compiler.sql_validator.PostgresAsWritten's parser."""


class CallsKeptParser(ProvisaPostgresParser):
    """provisa.transpiler.to_char.CallsKept's parser."""


class HexKeptParser(ProvisaPostgresParser):
    """provisa.transpiler.pg_functions._HexKept's parser."""


class DuckDBInputParser(ProvisaPostgresParser):
    """provisa.transpiler.transpile.DuckDBInput's parser."""
