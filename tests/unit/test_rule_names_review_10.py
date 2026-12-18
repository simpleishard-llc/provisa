# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0bed474f-295b-43fa-ad04-ab4713801e6b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule the Hasura importer writes applies, and a refusal names what the rule wrote
(REQ-039, REQ-263, REQ-1366, REQ-041).

The Hasura importer qualifies the row's side of a relationship filter with the table's own name
(``import_shared.filters``: ``_r1.id = orders.custId``), each name written as SQLGlot renders it,
so a camelCase physical column -- valid in Hasura, which names the column as the database stores
it -- is written unquoted. Inside a rule's subquery the branch reads the row's column only by its
name as PostgreSQL folds it (``rls._qualified_predicate``, ``_refuse_row_name_in_subquery``), so
``orders.custId`` is ``custid``, no column of the row, and every read and write of the table is
refused. The same column written bare in the same place is admitted as ``"custId"``.

A path column (a MongoDB field registered at ``doc.tag``) is served from its path on
Trino (``sql_rewrite.read_document_paths``); a rule's subquery reading the row's column correlated
reads the document's top-level field of that name instead."""

# Requirements: REQ-039, REQ-263, REQ-1366, REQ-041

from __future__ import annotations

import duckdb
import pytest
from sqlglot import exp

from provisa.compiler.rls import RuleNameUnanswered, read_rule
from provisa.compiler.sql_rewrite import read_document_paths
from provisa.compiler.stage2 import GovernanceContext
from provisa.import_shared.filters import Hop, bool_expr_to_sql
from tests.sql_text import apply_governance

_ORDERS, _CELLS = 1, 2
_DUCKDB = """
CREATE SCHEMA IF NOT EXISTS public;
CREATE TABLE public.orders(id INT, "custId" INT);
INSERT INTO public.orders VALUES (1, 1), (2, 2);
CREATE TABLE public.cells(id INT, fare INT);
INSERT INTO public.cells VALUES (1, 10), (2, 99);
"""


def _relations(table: str, name: str) -> Hop | None:
    return Hop("cells", [("custId", "id")], "public") if name == "cell" else None


def _imported() -> str:
    """The select permission ``{"cell": {"fare": {"_eq": 10}}}`` on orders, as the importer
    writes it: order 1 (its cell's fare is 10) alone is readable."""
    return bool_expr_to_sql(
        {"cell": {"fare": {"_eq": 10}}}, table="orders", row="orders", relations=_relations
    )


def _gov(rule: str) -> GovernanceContext:
    gov = GovernanceContext()
    gov.role_id = "customer"
    gov.can_write = True
    gov.table_map = {
        "public.orders": _ORDERS,
        "orders": _ORDERS,
        "public.cells": _CELLS,
        "cells": _CELLS,
    }
    gov.full_names = {_ORDERS: ("public", "orders"), _CELLS: ("public", "cells")}
    gov.all_columns = {
        _ORDERS: [("id", "integer"), ("custId", "integer")],
        _CELLS: [("id", "integer"), ("fare", "integer")],
    }
    gov.pk_columns = {_ORDERS: ["id"], _CELLS: ["id"]}
    every = {
        "columns": ["id", "custId"],
        "rows": None,
        "check": None,
        "presets": [],
        "role": "customer",
    }
    gov.write_grants = {_ORDERS: {op: {**every, "operation": op} for op in ("update", "delete")}}
    gov.rls_rules = {_ORDERS: read_rule(rule)}
    gov.write_rules = {}
    gov.write_ops = {_ORDERS: frozenset({"update", "delete"})}
    gov.write_returns_rows = {_ORDERS: True}
    gov.write_refused_forms = {_ORDERS: frozenset()}
    return gov


def _duckdb(sql: str) -> str:
    return exp.maybe_parse(sql, dialect="postgres").sql(dialect="duckdb")


def test_the_importer_writes_the_row_side_qualified_by_the_table():
    assert "orders.custId" in _imported()


@pytest.mark.parametrize(
    "sql", ["SELECT id FROM public.orders", "SELECT o.id FROM public.orders o"]
)
def test_an_imported_relationship_rule_on_a_camel_case_column_reads_the_rows_it_keeps(sql):
    """A valid Hasura select permission, imported, is a rule every read of the table applies:
    order 1 alone."""
    governed = apply_governance(sql, _gov(_imported()), session_vars={})
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert con.execute(_duckdb(governed)).fetchall() == [(1,)], governed


def test_an_imported_relationship_rule_on_a_camel_case_column_bounds_a_delete():
    governed = apply_governance(
        "DELETE FROM public.orders AS o WHERE o.id > 0", _gov(_imported()), session_vars={}
    )
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        con.execute(_duckdb(governed))
        kept = con.execute("SELECT id FROM public.orders ORDER BY id").fetchall()
    assert kept == [(2,)], governed


@pytest.mark.parametrize(
    "sql",
    ["SELECT id FROM public.orders", "DELETE FROM public.orders AS o WHERE o.id > 0"],
    ids=["read", "write"],
)
def test_a_refusal_names_what_the_rule_wrote_never_governances_own_name(sql):
    """Where a rule is refused, the message quotes the rule as its author wrote it and says what
    to write; ``_provisa_source`` and ``_provisa_target`` are names no author wrote (REQ-266)."""
    rule = "EXISTS (SELECT 1 FROM public.cells AS c WHERE c.id = orders.custid AND c.fare = 10)"
    with pytest.raises(RuleNameUnanswered) as refused:
        apply_governance(sql, _gov(rule), session_vars={})
    assert "_provisa_" not in str(refused.value), str(refused.value)


#: A MongoDB table read live on Trino, ``tag`` registered at ``doc.tag``.
_MONGO = ("mongo", "shop", "trips")
_PATHS = {_MONGO: {"tag": "doc.tag"}}


def test_a_rule_subquery_reads_the_row_s_path_column_from_its_path():
    """The row's ``tag`` correlated inside a rule's subquery is the served column, ``doc.tag``,
    as it is outside one: never the document's top-level ``tag`` field."""
    tree = exp.maybe_parse(
        'SELECT "_provisa_source"."id" FROM "mongo"."shop"."trips" AS "_provisa_source" '
        'WHERE "_provisa_source"."tag" = \'a\' AND EXISTS (SELECT 1 FROM "pg"."public"."cells" '
        'AS c WHERE c.tag = "_provisa_source"."tag")',
        dialect="trino",
    )
    read_document_paths(tree, _PATHS)
    inner = next(s for s in tree.find_all(exp.Select) if s is not tree)
    outer_where = tree.args["where"].this.this
    assert outer_where.sql(dialect="trino").startswith('"_provisa_source"."doc"."tag"'), tree.sql()
    assert '"_provisa_source"."doc"."tag"' in inner.sql(dialect="trino"), tree.sql(dialect="trino")
