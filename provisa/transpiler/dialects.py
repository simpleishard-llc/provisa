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
PostgreSQL's tokenizer is provisa.pgcatalog_core.pg_text's, which a code host's image carries too.
Each other dialect whose dollar quote's tag is an identifier, as PostgreSQL's is (sqlglot's
HEREDOC_TAG_IS_IDENTIFIER: its PostgreSQL's subclasses, and DuckDB), keeps its own settings on that
tokenizer's core, so ``$1,$2`` is two placeholders under every one of their names (REQ-913).

Imported by provisa.transpiler, after semantic_dialect has filled sqlglot's shared tables."""

# Requirements: REQ-913, REQ-2242, REQ-2167, REQ-2171, REQ-2050

from __future__ import annotations

from typing import Any

from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB as _DuckDB
from sqlglot.dialects.materialize import Materialize as _Materialize
from sqlglot.dialects.oracle import Oracle as _Oracle
from sqlglot.dialects.postgres import Postgres as _Postgres
from sqlglot.dialects.redshift import Redshift as _Redshift
from sqlglot.dialects.risingwave import RisingWave as _RisingWave
from sqlglot.dialects.dialect import Dialect
from sqlglot.tokens import Token

from provisa.pgcatalog_core.pg_text import ProvisaPostgresTokenizer
from provisa.transpiler import keyword_calls, oracle_dialect, sqlglot_ext
from provisa.transpiler.pg_syntax import quoted_call_sql
from provisa.transpiler.semantic_dialect import keyword_lambda_sql


#: Builds a tokenizer's core from that tokenizer's own settings, a ``$`` read as PostgreSQL reads it.
_dollars_as_postgresql = ProvisaPostgresTokenizer._init_core


def _make_anonymous_sql(base: type) -> Any:
    def anonymous_sql(self: Any, expression: exp.Anonymous) -> str:
        quoted = quoted_call_sql(self, expression)
        return quoted if quoted is not None else base.anonymous_sql(self, expression)

    return anonymous_sql


class ProvisaPostgresGenerator(_Postgres.Generator):  # type: ignore[name-defined,misc]
    """PostgreSQL's generator, a quoted call's name kept as written (pg_syntax.quoted_call_sql)."""

    anonymous_sql = _make_anonymous_sql(_Postgres.Generator)


class Postgres(_Postgres):
    Tokenizer = ProvisaPostgresTokenizer
    Parser = sqlglot_ext.ProvisaPostgresParser
    Generator = ProvisaPostgresGenerator


class Redshift(_Redshift):
    Parser = sqlglot_ext.ProvisaRedshiftParser

    class Tokenizer(_Redshift.Tokenizer):  # type: ignore[name-defined,misc]
        _init_core = _dollars_as_postgresql

    class Generator(_Redshift.Generator):  # type: ignore[name-defined,misc]
        anonymous_sql = _make_anonymous_sql(_Redshift.Generator)


class Materialize(_Materialize):
    Parser = sqlglot_ext.ProvisaMaterializeParser

    class Tokenizer(_Materialize.Tokenizer):  # type: ignore[name-defined,misc]
        _init_core = _dollars_as_postgresql

    class Generator(_Materialize.Generator):  # type: ignore[name-defined,misc]
        anonymous_sql = _make_anonymous_sql(_Materialize.Generator)


class RisingWave(_RisingWave):
    Parser = sqlglot_ext.ProvisaRisingWaveParser

    class Tokenizer(_RisingWave.Tokenizer):  # type: ignore[name-defined,misc]
        _init_core = _dollars_as_postgresql

    class Generator(_RisingWave.Generator):  # type: ignore[name-defined,misc]
        anonymous_sql = _make_anonymous_sql(_RisingWave.Generator)


# On sqlglot's own table, which the class below inherits: a writer registered on it later
# (bind_style.register_writer) is read too.
_DuckDB.Generator.TRANSFORMS.update(keyword_calls.DUCKDB_TRANSFORMS)


def _holds_one_relation(node: exp.Expr) -> bool:
    """Whether ``node`` is parentheses in a FROM around one relation that is no query, no join and
    no pivot, at any depth of parentheses."""
    if not isinstance(node, exp.Subquery):
        return False
    held = node.this
    if held.args.get("joins") or held.args.get("pivots"):
        return False
    if isinstance(held, exp.Subquery):
        return bool(held.args.get("alias")) or _holds_one_relation(held)
    return isinstance(held, (exp.Table, exp.Lateral, exp.Unnest))


class DuckDB(_DuckDB):
    Parser = sqlglot_ext.ProvisaDuckDBParser

    class Tokenizer(_DuckDB.Tokenizer):  # type: ignore[name-defined,misc]
        _init_core = _dollars_as_postgresql

    class Generator(_DuckDB.Generator):  # type: ignore[name-defined,misc]
        """DuckDB's generator, each keyword that is a value written as a call (keyword_calls)."""

        lambda_sql = keyword_lambda_sql

        def anonymous_sql(self, expression: exp.Anonymous) -> str:
            written = keyword_calls.duckdb_macro_sql(self, expression)
            return super().anonymous_sql(expression) if written is None else written

        def dot_sql(self, expression: exp.Dot) -> str:
            written = keyword_calls.duckdb_macro_sql(self, expression)
            return super().dot_sql(expression) if written is None else written

        def wrap(self, expression: exp.Expr | str) -> str:
            """A relation alone in parentheses (``FROM (trips)``, ``FROM (unnest(l)) AS u(n)``)
            without them: DuckDB 2.0.1 reads parentheses in a FROM around a query or a join only.
            Where they carry an alias, it names a query of the relation, so it hides the
            relation's own name and renames its columns as it did around the parentheses."""
            if isinstance(expression, str) or not _holds_one_relation(expression):
                return super().wrap(expression)
            relation = self.sql(expression, "this")
            if not expression.args.get("alias"):
                return relation
            # REQ-913: writer -- the DuckDB generator writes the relation's query once at emission.
            return super().wrap(f"SELECT * FROM {relation}")

        def neg_sql(self, expression: exp.Neg) -> str:
            """-2147483648 as the integer it is on PostgreSQL: DuckDB 2.0.1 types it BIGINT, and
            its functions of an INTEGER refuse one."""
            written = super().neg_sql(expression)
            number = expression.this.unnest()
            least = isinstance(number, exp.Literal) and not number.is_string
            if not least or number.name != "2147483648" or isinstance(expression.parent, exp.Cast):
                return written
            # REQ-913: writer -- the DuckDB generator writes the literal's type once at emission.
            return f"CAST({written} AS INT)"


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


def tokens(sql: str, dialect: str) -> list[Token]:  # REQ-913
    """``sql``'s tokens, read by the dialect named ``dialect``: Provisa's own where it has one, as
    this module registers them. Text that is always PostgreSQL's is read by pg_text.pg_tokens."""
    return Dialect.get_or_raise(dialect).tokenize(sql)
