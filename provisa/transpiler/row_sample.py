# Copyright (c) 2026 Kenneth Stott
# Canary: 314761a1-de54-494e-b25a-437140fbaecf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row sample, ``TABLESAMPLE BERNOULLI (<pct>)``, on a dialect that has no such clause (REQ-478).

The compiler writes a root field's ``sample`` as PostgreSQL's per-row sample: each row is kept,
independently, with the given percentage. Where the target writes that clause as itself (DuckDB,
Trino, Snowflake, Databricks) it is left to the writer. Elsewhere SQLGlot drops it (MySQL's family,
Redshift: every row is read), or writes a clause the engine refuses (ClickHouse's SAMPLE wants a
sampling key, BigQuery and SQL Server sample only by block, Oracle's SAMPLE takes no method). There
the sampled table is read through a derived table keeping each row for which a per-row random
number in [0, 1) is below the fraction::

    FROM (SELECT * FROM t WHERE RAND() < 0.215) AS a

which is the same sample: each row kept independently with the same probability. SQL Server's
RAND() is drawn once per statement, so it is seeded per row there (``RAND(CHECKSUM(NEWID()))``)."""

# Requirements: REQ-478

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.compiler.join_groups import put_in_place

#: Each dialect whose writer has no per-row sample. Each writes its own per-row random number in
#: [0, 1) of SQLGlot's RAND (RAND(), RANDOM(), randCanonical(), DBMS_RANDOM.VALUE()).
_UNSEEDED = frozenset(
    {
        "bigquery",
        "clickhouse",
        "doris",
        "exasol",
        "mysql",
        "oracle",
        "redshift",
        "singlestore",
        "starrocks",
    }
)
#: Those whose RAND() is drawn once per statement: seeded per row from a new id.
_SEEDED_PER_ROW = frozenset({"fabric", "tsql"})


def mentioned(said: str) -> bool:
    """Whether the statement's text holds a sample (REQ-913: walk-test, decides only the walk)."""
    return "TABLESAMPLE" in said.upper()


def rows_sampled(tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` with each table's ``TABLESAMPLE BERNOULLI`` written as a per-row filter on a
    dialect of :data:`_UNSEEDED` or :data:`_SEEDED_PER_ROW`; unchanged on any other."""
    if dialect not in _UNSEEDED and dialect not in _SEEDED_PER_ROW:
        return tree
    for table in list(tree.find_all(exp.Table)):
        sample = _row_sample(table.args.get("sample"))
        if sample is None:
            continue
        alias = table.args.get("alias")
        base = table.copy()
        base.set("sample", None)
        base.set("alias", None)
        base.set("joins", None)
        kept = exp.LT(this=_per_row_random(dialect), expression=_fraction(sample))
        read = exp.select(exp.Star()).from_(base).where(kept)
        alias_name = alias.this.copy() if alias is not None else exp.to_identifier(base.name)
        put_in_place(table, exp.Subquery(this=read, alias=exp.TableAlias(this=alias_name)))
    return tree


def _per_row_random(dialect: str) -> exp.Expr:
    """A random number in [0, 1) drawn for each row on ``dialect``."""
    if dialect in _SEEDED_PER_ROW:
        new_id = exp.Anonymous(this="NEWID", expressions=[])
        return exp.Rand(this=exp.Anonymous(this="CHECKSUM", expressions=[new_id]))
    return exp.Rand()


def _row_sample(sample: exp.Expr | None) -> exp.TableSample | None:
    """``sample`` when it is PostgreSQL's per-row sample of a percentage, with no seed; None for
    any other (none, a block sample, a row count, a seeded one)."""
    if not isinstance(sample, exp.TableSample):
        return None
    method = sample.args.get("method")
    if method is None or method.name.upper() != "BERNOULLI":
        return None
    if sample.args.get("percent") is None or sample.args.get("seed") is not None:
        return None
    return sample


def _fraction(sample: exp.TableSample) -> exp.Expr:
    """The sample's percentage as a fraction of 1."""
    percent = sample.args["percent"]
    if isinstance(percent, exp.Literal) and not percent.is_string:
        return exp.Literal.number(float(percent.this) / 100)
    return exp.Div(this=percent.copy(), expression=exp.Literal.number("100.0"))
