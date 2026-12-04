# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7d52e4-93a1-4f6c-8d2e-5a18c7f03e96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A synthetic pipeline module for the REQ-913 guard's own tests: one site of each kind the
scanner finds, the allowed steps carrying their comment, and non-SQL string work it must not flag.
Read as source by the guard test, never imported by the product."""

# Requirements: REQ-913
# ruff: noqa: S608

from __future__ import annotations

import logging
import re

import sqlglot

from provisa.transpiler.polyfill.grid import Feature, Limitation
from provisa.transpiler.polyfill.notation import Refusal

log = logging.getLogger(__name__)

_LIMIT_RE = re.compile(r"\bLIMIT\s+\d+", re.IGNORECASE)


def regex_edit(sql: str) -> str:
    return re.sub(r"\bFROM\s+orders\b", "FROM sales.orders", sql)


def compiled_regex_edit(sql: str) -> str:
    return _LIMIT_RE.sub("LIMIT 10", sql)


def regex_read(sql: str) -> bool:
    return re.search(r"\bUNION\b", sql) is not None


def str_replace(sql: str) -> str:
    return sql.replace("{alias}", "t0")


def fstring(table: str, cond: str) -> str:
    return f"SELECT * FROM {table} WHERE {cond}"


def form_call(value: str) -> str:
    return f"date_trunc('day', {value})"


def concat(where: str) -> str:
    return "SELECT 1 WHERE " + where


def format_call(value: str) -> str:
    return "CAST({} AS BIGINT)".format(value)


def reparse(tree: sqlglot.exp.Expression) -> sqlglot.exp.Expression:
    return sqlglot.parse_one(tree.sql(dialect="postgres"), read="postgres")


def parse_text(statement_text: str) -> sqlglot.exp.Expression:
    return sqlglot.parse_one(statement_text, read="postgres")


def rendered_read(tree: sqlglot.exp.Expression) -> bool:
    return "UPDATE" in tree.sql().upper()


def tainted_regex(sql: str) -> list[str]:
    view = sql.lower()
    return re.findall(r"\w+", view)


# -- allowed steps, each with its comment -----------------------------------------------------


def client_statement(sql: str) -> sqlglot.exp.Expression:
    # REQ-913: client-statement, the client's statement read once where it enters the pipeline.
    return sqlglot.parse_one(sql, read="postgres")


def walk_test(sql: str) -> bool:
    return (
        re.search(r"\bJOIN\b", sql) is not None
    )  # REQ-913: walk-test, decides whether to walk joins


# -- not SQL text manipulation ----------------------------------------------------------------

_TEMPLATE = sqlglot.parse_one("SELECT 1 AS one")


def message(name: str) -> None:
    log.warning(f"SELECT on {name} was refused")
    if not name:
        raise ValueError(f"no table named {name} in the FROM list")


def prose(name: str) -> str:
    return f"the column {name} is not visible to this role in any WHERE clause"


def identifier(name: str) -> str:
    return name.replace("-", "_")


def tree_replace(node: sqlglot.exp.Expression, other: sqlglot.exp.Expression) -> None:
    node.replace(other)


def unnamed_comment(sql: str) -> sqlglot.exp.Expression:
    # REQ-913: because we must (names no allowed step, so it is still a site)
    return sqlglot.parse_one(sql, read="postgres")


def grid_message(name: str, dialect: str) -> Feature:
    refused = Refusal("0A000", f"{name} of a NULL is refused on {dialect}")
    held = Limitation(text=f"A NULL of {name} AS text: the call is refused.", refusal=refused)
    return Feature(name, "family", f"{name} of a NULL: PostgreSQL's NULL.", read=held)


def grid_record_sql(name: str) -> Feature:
    return Feature(name, "family", "a summary", read=f"SELECT {name} FROM t")


def docstring(function: object, name: str) -> None:
    function.__doc__ = f"{name} over a window: NULL where DuckDB answers its default."
