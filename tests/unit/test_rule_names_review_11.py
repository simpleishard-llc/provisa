# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5b1f0c3e-7a2d-4e8b-9c61-d40a8e2f7b19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule whose subquery reads the row's path column correlated reads it at its path on every
level of the governed chain -- the row's read, the kept-mutation overlay (REQ-1942), the member
projection (REQ-1620) and the faked projection (REQ-1494) -- on Trino's live MongoDB catalog
(``sql_rewrite.read_document_paths``) (REQ-039, REQ-263).

The table here is that shape in DuckDB (a STRUCT), as ``test_governed_path_columns`` builds it,
with one more top-level field the model does not register: ``customer_tier``, set to ``gold`` on
order 2 alone, whose served tier (``customer_profile.tier``) is ``silver``. The rule keeps a row
whose served tier ``tiers`` allows (gold): orders 1 and 3. A rule that read the document's
top-level field in place of the served column would keep order 2."""

# Requirements: REQ-039, REQ-041, REQ-263, REQ-1494, REQ-1620, REQ-1942

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.compiler import stage2
from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads, RuleNameUnanswered, as_rule, read_rule
from provisa.compiler.sql_rewrite import read_document_paths
from provisa.compiler.stage2 import GovernanceContext
from provisa.fakes import digest as digest_mod
from provisa.fakes.duckdb_functions import register
from provisa.security.masking import MaskingRule, MaskType
from tests.sql_text import apply_governance

_TID, _TIERS = 3, 4
_COLUMNS = [
    ("order_id", "integer"),
    ("status", "varchar"),
    ("channel", "varchar"),
    ("customer_tier", "varchar"),
]
_PATHS = {("mongo", "db", "order_docs"): {"customer_tier": "customer_profile.tier"}}
_LOG = ("mongo", "db", "order_docs_log")

#: The rule's subquery reads the row's served tier: bare, and qualified by the table's name.
_RULES = {
    "bare": "EXISTS (SELECT 1 FROM mongo.db.tiers t WHERE t.name = customer_tier AND t.ok)",
    "qualified": (
        "EXISTS (SELECT 1 FROM mongo.db.tiers t WHERE t.name = order_docs.customer_tier AND t.ok)"
    ),
}


@pytest.fixture
def con(monkeypatch):
    monkeypatch.setattr(digest_mod, "_key", b"k" * 32)
    c = duckdb.connect()
    register(c)
    c.execute("ATTACH ':memory:' AS mongo")
    c.execute("CREATE SCHEMA mongo.db")
    c.execute(
        "CREATE TABLE mongo.db.order_docs (order_id INTEGER, status VARCHAR, channel VARCHAR, "
        "customer_profile STRUCT(tier VARCHAR), customer_tier VARCHAR)"
    )
    c.execute(
        "INSERT INTO mongo.db.order_docs VALUES "
        "(1, 'open', 'web', {'tier': 'gold'}, NULL), "
        "(2, 'closed', 'store', {'tier': 'silver'}, 'gold'), "
        "(3, 'open', 'store', {'tier': 'gold'}, NULL)"
    )
    # The rule's table, named as governance names it (``db.tiers``).
    c.execute("CREATE SCHEMA db")
    c.execute("CREATE TABLE db.tiers (name VARCHAR, ok BOOLEAN)")
    c.execute("INSERT INTO db.tiers VALUES ('gold', TRUE), ('silver', FALSE)")
    c.execute(
        'CREATE TABLE mongo.db.order_docs_log ("__seq" BIGINT, "__op" VARCHAR, order_id INTEGER, '
        "status VARCHAR, channel VARCHAR, customer_tier VARCHAR)"
    )
    c.execute("INSERT INTO mongo.db.order_docs_log VALUES (1, 'upsert', 3, 'open', 'web', 'gold')")
    return c


def _gov(rule: str, level: str) -> GovernanceContext:
    gov = GovernanceContext(role_id="analyst")
    gov.table_map = {
        "mongo.db.order_docs": _TID,
        "db.order_docs": _TID,
        "order_docs": _TID,
        "mongo.db.tiers": _TIERS,
        "db.tiers": _TIERS,
    }
    gov.full_names = {_TID: ("db", "order_docs"), _TIERS: ("db", "tiers")}
    gov.all_columns = {_TID: list(_COLUMNS), _TIERS: [("name", "varchar"), ("ok", "boolean")]}
    gov.visible_columns = {_TID: None, _TIERS: None}
    gov.rls_rules = {_TID: as_rule(rule)}
    if level in ("fakes", "every"):
        gov.masking_rules[(_TID, "status")] = (
            MaskingRule(MaskType.fake, fake="categories((a, b))"),
            "varchar",
        )
        stage2._bind_fakes(gov)
    if level in ("kept", "every"):
        gov.kept = {_TID: (_LOG, ["order_id"])}
    if level in ("members", "every"):
        gov.member_reads = {
            _TID: MemberReads(
                flags=(as_rule("status = 'open'"), as_rule("status = 'closed'")),
                columns={"channel": ((PLAIN, None, "varchar"), (HIDDEN, None, "varchar"))},
            )
        }
    return gov


def _run(con, governed: str) -> list[tuple]:
    tree = sqlglot.parse_one(governed, read="postgres")
    read_document_paths(tree, _PATHS)
    return con.execute(tree.sql(dialect="duckdb")).fetchall()


@pytest.mark.parametrize("rule", list(_RULES))
@pytest.mark.parametrize("level", ["plain", "fakes", "kept", "members", "every"])
def test_a_rule_subquery_reads_the_rows_path_column_at_its_path_on_every_level(con, rule, level):
    sql = "SELECT d.order_id FROM mongo.db.order_docs d ORDER BY d.order_id"
    governed = apply_governance(sql, _gov(_RULES[rule], level))
    assert _run(con, governed) == [(1,), (3,)], governed


@pytest.mark.parametrize("rule", list(_RULES))
@pytest.mark.parametrize("level", ["members", "every"])
def test_a_member_flag_subquery_reads_the_rows_path_column_at_its_path(con, rule, level):
    """A member's flag is a rule over the row too: the member that admits the gold rows reads
    ``channel``; the other admits every row and is not served it. Order 2's channel (store) is
    read by no member: its served tier is silver."""
    gov = _gov("TRUE", level)
    gov.member_reads = {
        _TID: MemberReads(
            flags=(as_rule(_RULES[rule]), as_rule("TRUE")),
            columns={"channel": ((PLAIN, None, "varchar"), (HIDDEN, None, "varchar"))},
        )
    }
    sql = "SELECT d.order_id, d.channel FROM mongo.db.order_docs d ORDER BY d.order_id"
    governed = apply_governance(sql, gov)
    rows = _run(con, governed)
    assert [r[0] for r in rows] == [1, 2, 3] and rows[1][1] is None, governed


# -- refusals name what the author wrote, on the write route too (REQ-266) ----------------------

_ORDERS, _CELLS = 1, 2


def _orders_gov(rule: str, columns: tuple[str, ...] = ("id", "custId")) -> GovernanceContext:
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
        _ORDERS: [(c, "varchar" if c != "id" else "integer") for c in columns],
        _CELLS: [("id", "integer"), ("fare", "integer")],
    }
    gov.pk_columns = {_ORDERS: ["id"], _CELLS: ["id"]}
    every = {
        "columns": list(columns),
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


_MISSPELT = {
    "a bare name a relation answers in another case": (
        'EXISTS (SELECT 1 FROM public.cells c WHERE FARE = 10 AND c.id = orders."custId")'
    ),
    "a qualified name in another case": (
        'EXISTS (SELECT 1 FROM public.cells c WHERE c.FARE = 10 AND c.id = orders."custId")'
    ),
    "an unaliased relation's name in another case": (
        'EXISTS (SELECT 1 FROM public.cells WHERE cells.FARE = 10 AND cells.id = orders."custId")'
    ),
}


@pytest.mark.parametrize("rule", list(_MISSPELT))
@pytest.mark.parametrize(
    "sql",
    ["SELECT id FROM public.orders", "DELETE FROM public.orders AS o WHERE o.id > 0"],
    ids=["read", "write"],
)
def test_a_refusal_on_any_route_quotes_the_rule_as_written_and_says_what_it_can_write(sql, rule):
    """The write route reads each relation of the rule under ``_provisa_rule_N``
    (``write_admission._own_relations_reserved``); a refusal quotes the rule as its author wrote
    it and says what to write -- never a reserved name, which no rule may carry (REQ-266)."""
    with pytest.raises(RuleNameUnanswered) as refused:
        apply_governance(sql, _orders_gov(_MISSPELT[rule]), session_vars={})
    assert "_provisa_" not in str(refused.value), str(refused.value)


def test_a_refusal_of_a_row_column_inside_a_subquery_says_what_to_write():
    rule = "EXISTS (SELECT 1 FROM public.cells c WHERE c.fare = 10 AND c.id = orders.nope)"
    with pytest.raises(RuleNameUnanswered) as refused:
        apply_governance("SELECT id FROM public.orders", _orders_gov(rule), session_vars={})
    assert "Write" in str(refused.value) or "Qualify" in str(refused.value), str(refused.value)


# -- the importer writes each column so PostgreSQL reads it as that column (REQ-041, REQ-263) ---

_KEYWORD_DDL = """
CREATE SCHEMA IF NOT EXISTS public;
CREATE TABLE public.orders(id INT, "{col}" VARCHAR);
INSERT INTO public.orders VALUES (1, 'u1'), (2, 'u2');
"""


@pytest.mark.parametrize("col", ["current_user", "session_user", "from", "desc", "end"])
def test_an_imported_rule_on_a_column_named_like_a_keyword_reads_that_column(col):
    """A Hasura column may be named as a SQL keyword or a niladic function. Written bare,
    ``current_user = 'u1'`` compares the engine's login role, and ``from = 'u1'`` does not parse:
    the importer quotes such a name, so the rule reads the column -- order 1 alone."""
    from provisa.import_shared.filters import bool_expr_to_sql

    rule = bool_expr_to_sql({col: {"_eq": "u1"}}, table="orders", row="orders")
    governed = apply_governance(
        "SELECT id FROM public.orders", _orders_gov(rule, ("id", col)), session_vars={}
    )
    with duckdb.connect() as c:
        c.execute(_KEYWORD_DDL.format(col=col))
        rows = c.execute(sqlglot.transpile(governed, read="postgres", write="duckdb")[0]).fetchall()
    assert rows == [(1,)], governed
