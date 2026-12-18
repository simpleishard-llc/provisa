# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 239d51ef-4e5e-4ded-a623-952be16ba9c6
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Hasura or DDN permission filter on a column named like a SQL keyword or a niladic function
reads that column. Written bare, ``current_user = 'u1'`` compares the engine's login role (and
with ``_neq`` keeps every row), and ``from = 'u1'`` does not parse: the importers quote every name
that is a keyword in PostgreSQL (pg_get_keywords) or in any sqlglot dialect a rule may be
transpiled to (REQ-041, REQ-263)."""

# Requirements: REQ-041, REQ-263

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

import provisa.core.source_registry  # noqa: F401  registers Provisa's sqlglot dialects
from provisa.compiler.rls import read_rule
from provisa.compiler.stage2 import GovernanceContext
from provisa.ddn.mapper import _ddn_filter_to_sql
from provisa.import_shared.filters import bool_expr_to_sql, sql_identifier
from provisa.pgcatalog_core.pg17_overloads import PG_KEYWORDS
from tests.sql_text import apply_governance

_ORDERS = 1

_DDL = """
CREATE SCHEMA IF NOT EXISTS public;
CREATE TABLE public.orders(id INT, "{col}" VARCHAR);
INSERT INTO public.orders VALUES (1, 'u1'), (2, 'u2');
"""

#: Columns whose bare name is a keyword, a niladic function or a literal in PostgreSQL.
_KEYWORD_COLUMNS = [
    "current_user",
    "session_user",
    "current_timestamp",
    "current_schema",
    "localtimestamp",
    "true",
    "false",
    "null",
    "from",
    "desc",
    "end",
    "on",
    "only",
    "case",
    "when",
]


def _gov(rule: str, col: str) -> GovernanceContext:
    gov = GovernanceContext()
    gov.role_id = "customer"
    gov.table_map = {"public.orders": _ORDERS, "orders": _ORDERS}
    gov.full_names = {_ORDERS: ("public", "orders")}
    gov.all_columns = {_ORDERS: [("id", "integer"), (col, "varchar")]}
    gov.pk_columns = {_ORDERS: ["id"]}
    gov.rls_rules = {_ORDERS: read_rule(rule)}
    return gov


def _kept(rule: str, col: str) -> list[tuple]:
    governed = apply_governance("SELECT id FROM public.orders", _gov(rule, col), session_vars={})
    with duckdb.connect() as c:
        c.execute(_DDL.format(col=col))
        sql = sqlglot.transpile(governed, read="postgres", write="duckdb")[0]
        return sorted(c.execute(sql).fetchall())


@pytest.mark.parametrize("col", _KEYWORD_COLUMNS)
@pytest.mark.parametrize(("op", "kept"), [("_eq", [(1,)]), ("_neq", [(2,)])])
def test_an_imported_hasura_rule_on_a_keyword_column_reads_that_column(col, op, kept):
    assert _kept(bool_expr_to_sql({col: {op: "u1"}}, table="orders"), col) == kept


@pytest.mark.parametrize("col", _KEYWORD_COLUMNS)
@pytest.mark.parametrize(("op", "kept"), [("_eq", [(1,)]), ("_neq", [(2,)])])
def test_an_imported_ddn_rule_on_a_keyword_column_reads_that_column(col, op, kept):
    assert _kept(_ddn_filter_to_sql({col: {op: "u1"}}, {col: col}), col) == kept


def _dialect_keywords() -> set[str]:
    words: set[str] = {word for word, *_ in PG_KEYWORDS}
    for dialect in Dialect.classes.values():
        words |= {k.lower() for k in dialect.tokenizer_class.KEYWORDS if k.isidentifier()}
        words |= {k.lower() for k in dialect.generator_class.RESERVED_KEYWORDS}
    return words


def _reads_a_comparison(dialect: str) -> bool:
    """Whether ``dialect`` is a SQL dialect a rule can be written in: ``id = 1`` reads back as a
    comparison of a column (DAX and PRQL are query languages that do not)."""
    try:
        node = sqlglot.parse_one(sqlglot.transpile("id = 1", write=dialect)[0], read=dialect)
    except sqlglot.errors.SqlglotError:
        return False
    return isinstance(node, exp.EQ) and isinstance(node.this, exp.Column)


@pytest.mark.parametrize("dialect", sorted(d for d in Dialect.classes if _reads_a_comparison(d)))
def test_every_keyword_column_reads_back_as_that_column_in_every_dialect(dialect):
    """Each keyword, rendered by ``sql_identifier`` and transpiled from PostgreSQL to ``dialect``
    (every sqlglot dialect, Provisa's own registered by ``source_registry``), reads back as a
    column of that name."""
    wrong = []
    for word in sorted(_dialect_keywords()):
        text = f"{sql_identifier(word)} = 1"
        try:
            out = sqlglot.transpile(text, read="postgres", write=dialect)[0]
            node = sqlglot.parse_one(out, read=dialect)
        except sqlglot.errors.SqlglotError as e:
            wrong.append((word, str(e).splitlines()[0]))
            continue
        left = node.this if isinstance(node, exp.EQ) else None
        if not isinstance(left, exp.Column) or left.name != word:
            wrong.append((word, out))
    assert not wrong, wrong


@pytest.mark.parametrize("name", ["id", "amount", "_r1", "order_id"])
def test_a_plain_name_is_written_as_it_is(name):
    assert sql_identifier(name) == name
