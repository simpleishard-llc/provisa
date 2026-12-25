# Copyright (c) 2026 Kenneth Stott
# Canary: 02c4748e-8d9b-4efc-9d43-edaf80404749
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Provisa's sqlglot dialects: sqlglot's, with Provisa's parsers and generators (REQ-2242).

Each class is a subclass of sqlglot's dialect of the same name, so sqlglot's registry resolves the
name to it (``Dialect.get_or_raise("postgres")``, ``read="postgres"``): every statement Provisa
reads or writes by a dialect's name goes through Provisa's subclasses, and sqlglot's own classes
are never changed. The parsers are provisa.transpiler.sqlglot_ext's (compiled with sqlglot on its
compiled build); the generators are subclasses here, as Provisa makes generator subclasses of its
own at run time (bind_style, federation.sql_nodes), which the compiled build allows for generators.
The tokenizer is here too: sqlglot's Tokenizer stays interpreted on its compiled build.

Imported by provisa.transpiler, after semantic_dialect has filled sqlglot's shared tables."""

# Requirements: REQ-2242, REQ-2167, REQ-2171, REQ-2050

from __future__ import annotations

from typing import Any

from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB as _DuckDB
from sqlglot.dialects.materialize import Materialize as _Materialize
from sqlglot.dialects.oracle import Oracle as _Oracle
from sqlglot.dialects.postgres import Postgres as _Postgres
from sqlglot.dialects.redshift import Redshift as _Redshift
from sqlglot.dialects.risingwave import RisingWave as _RisingWave
from sqlglot.tokenizer_core import TokenizerCore

from provisa.transpiler import oracle_dialect, sqlglot_ext
from provisa.transpiler.pg_syntax import quoted_call_sql
from provisa.transpiler.semantic_dialect import keyword_lambda_sql


def _make_anonymous_sql(base: type) -> Any:
    def anonymous_sql(self: Any, expression: exp.Anonymous) -> str:
        quoted = quoted_call_sql(self, expression)
        return quoted if quoted is not None else base.anonymous_sql(self, expression)

    return anonymous_sql


class ProvisaPostgresGenerator(_Postgres.Generator):  # type: ignore[name-defined,misc]
    """PostgreSQL's generator, a quoted call's name kept as written (pg_syntax.quoted_call_sql), and
    a PIVOT, which semantic SQL has and PostgreSQL has not (REQ-2474, compiler/pivot.py): sqlglot's
    leaves one out of the text, and the statement read again would answer without it."""

    TRANSFORMS = {k: v for k, v in _Postgres.Generator.TRANSFORMS.items() if k is not exp.Pivot}

    anonymous_sql = _make_anonymous_sql(_Postgres.Generator)


class ProvisaPostgresTokenizer(_Postgres.Tokenizer):  # type: ignore[name-defined,misc]
    """PostgreSQL's tokenizer on :class:`sqlglot_ext.ProvisaPostgresTokenizerCore`."""

    def _init_core(self) -> TokenizerCore:
        # sqlglot's Tokenizer._init_core, the core built as Provisa's subclass.
        return sqlglot_ext.ProvisaPostgresTokenizerCore(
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


class Postgres(_Postgres):
    Tokenizer = ProvisaPostgresTokenizer
    Parser = sqlglot_ext.ProvisaPostgresParser
    Generator = ProvisaPostgresGenerator


class Redshift(_Redshift):
    Parser = sqlglot_ext.ProvisaRedshiftParser

    class Generator(_Redshift.Generator):  # type: ignore[name-defined,misc]
        anonymous_sql = _make_anonymous_sql(_Redshift.Generator)


class Materialize(_Materialize):
    Parser = sqlglot_ext.ProvisaMaterializeParser

    class Generator(_Materialize.Generator):  # type: ignore[name-defined,misc]
        anonymous_sql = _make_anonymous_sql(_Materialize.Generator)


class RisingWave(_RisingWave):
    Parser = sqlglot_ext.ProvisaRisingWaveParser

    class Generator(_RisingWave.Generator):  # type: ignore[name-defined,misc]
        anonymous_sql = _make_anonymous_sql(_RisingWave.Generator)


class DuckDB(_DuckDB):
    Parser = sqlglot_ext.ProvisaDuckDBParser

    class Generator(_DuckDB.Generator):  # type: ignore[name-defined,misc]
        lambda_sql = keyword_lambda_sql


class ProvisaOracleGenerator(_Oracle.Generator):  # type: ignore[name-defined,misc]
    """Oracle's generator, TIMESTAMP WITH LOCAL TIME ZONE and a zoned string-to-time written as
    Oracle has them (oracle_dialect)."""

    TRANSFORMS: dict[type[exp.Expr], Any] = {
        **_Oracle.Generator.TRANSFORMS,
        exp.StrToTime: oracle_dialect.str_to_time_sql,
    }

    def datatype_sql(self, expression: exp.DataType) -> str:
        if not expression.is_type(exp.DType.TIMESTAMPLTZ):
            return super().datatype_sql(expression)
        # Oracle's spelling: the precision after TIMESTAMP, the zone clause after it.
        plain = expression.copy()
        plain.set("this", exp.DType.TIMESTAMP)
        # REQ-913: writer -- the dialect generator writes Oracle's TIMESTAMP(p) WITH LOCAL TIME
        # ZONE once at emission from its type node; SQLGlot's Oracle generator writes
        # TIMESTAMPLTZ(p), and a type mapping would put the precision after the zone clause.
        return f"{super().datatype_sql(plain)} WITH LOCAL TIME ZONE"


class Oracle(_Oracle):
    TIME_MAPPING = {**_Oracle.TIME_MAPPING, **oracle_dialect.ZONE_TIME_MAPPING}
    Parser = sqlglot_ext.ProvisaOracleParser
    Generator = ProvisaOracleGenerator
