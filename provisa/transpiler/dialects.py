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

from provisa.transpiler import oracle_dialect, sqlglot_ext
from provisa.transpiler.pg_syntax import quoted_call_sql
from provisa.transpiler.semantic_dialect import keyword_lambda_sql


def _make_anonymous_sql(base: type) -> Any:
    def anonymous_sql(self: Any, expression: exp.Anonymous) -> str:
        quoted = quoted_call_sql(self, expression)
        return quoted if quoted is not None else base.anonymous_sql(self, expression)

    return anonymous_sql


class ProvisaPostgresGenerator(_Postgres.Generator):  # type: ignore[name-defined,misc]
    """PostgreSQL's generator, a quoted call's name kept as written (pg_syntax.quoted_call_sql)."""

    anonymous_sql = _make_anonymous_sql(_Postgres.Generator)


class Postgres(_Postgres):
    Tokenizer = sqlglot_ext.ProvisaPostgresTokenizer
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
