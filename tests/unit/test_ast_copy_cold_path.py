# Copyright (c) 2026 Kenneth Stott
# Canary: 535e9cad-db98-4a33-b1a7-0d127c5b79ef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a cold request copies no tree it built and drops (docs/perf/ast-copy-profile.md).

Each site below built the tree it copied, and nothing read the tree after the copy: the plan-cache
shape digest (``stage_trace.redact_sql``, ``prepared._shape_digest_from_tree``), stage 2's governed
relation builders, and the retired V004 pass of the V-rule check. Every SQLGlot tree copy
(``Expression.__deepcopy__``) is counted by the Provisa function that asked for it and the SQLGlot
entry it asked through (``copy``, ``transform``, ``sql``, ``alias_``, ``select``, ``from_``)."""

# Requirements: REQ-913

from __future__ import annotations

import hashlib
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

import sqlglot
import sqlglot.expressions as exp
from sqlglot.expressions import core

from provisa.compiler.compiled_query_cache import sql_shape_digest
from provisa.compiler.prepared import _shape_digest_from_tree, _structure
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.stage2 import GovernanceContext
from provisa.observability.stage_trace import redact_sql
from provisa.security.masking import MaskingRule, MaskType
from tests.sql_text import apply_governance, validate_sql


#: What :func:`_asker` sees of ``tree.copy()``: sqlglot's method, or on its compiled build, whose
#: own functions have no frame, the first Python function it calls (``copy.deepcopy``).
_COPY_ENTRY = "copy" if str(core.__file__).endswith(".py") else "deepcopy"


def _asker() -> tuple[str, str]:
    """The Provisa function that asked for a copy, and the outermost SQLGlot function it called."""
    frame = sys._getframe(2)
    entry = "?"
    while frame is not None:
        name = frame.f_code.co_filename
        if "/sqlglot/" in name or name.endswith("/copy.py"):
            entry = frame.f_code.co_name
        elif "/provisa/" in name:
            return frame.f_code.co_name, entry
        frame = frame.f_back
    return "?", entry


@contextmanager
def _copies() -> Iterator[Counter[tuple[str, str]]]:
    seen: Counter[tuple[str, str]] = Counter()
    real = exp.Expression.__deepcopy__

    def deepcopy(self, memo):  # type: ignore[no-untyped-def]
        seen[_asker()] += 1
        return real(self, memo)

    exp.Expression.__deepcopy__ = deepcopy  # type: ignore[method-assign]
    try:
        yield seen
    finally:
        exp.Expression.__deepcopy__ = real  # type: ignore[method-assign]


_STATEMENT = "SELECT a, b FROM s.t WHERE c = 1 AND d IN ('x', 'y') LIMIT 10"


def _blanked_as_written(sql: str) -> str:
    """The blanked text as the copying form wrote it: parse, blank each literal on a copy, write."""

    def blank(node: exp.Expr) -> exp.Expr:
        return exp.Placeholder() if isinstance(node, exp.Literal) else node

    return sqlglot.parse_one(sql, read="postgres").transform(blank).sql(dialect="postgres")


# -- plan-cache key: the redacted text --------------------------------------------------------------


def test_redacting_a_statement_copies_no_tree():
    with _copies() as seen:
        redact_sql(_STATEMENT)
    assert not seen, dict(seen)


def test_the_redacted_text_is_unchanged():
    assert redact_sql(_STATEMENT) == _blanked_as_written(_STATEMENT)


# -- plan-cache key: the shape digest from a parsed tree ---------------------------------------------


def test_the_shape_digest_copies_the_tree_once():
    tree = sqlglot.parse_one(_STATEMENT, read="postgres")
    with _copies() as seen:
        _shape_digest_from_tree(tree)
    assert sum(seen.values()) == 1, dict(seen)
    assert seen[("_shape_digest_from_tree", _COPY_ENTRY)] == 1


def test_the_shape_digest_leaves_the_callers_tree_as_it_was():
    tree = sqlglot.parse_one(_STATEMENT, read="postgres")
    written = tree.sql(dialect="postgres")
    _shape_digest_from_tree(tree)
    assert tree.sql(dialect="postgres") == written
    assert any(isinstance(n, exp.Literal) for n in tree.walk())


def test_the_shape_digest_is_the_text_digest():
    """The blanked text and the blanked tree's structure, which holds what a writer leaves out
    (a PIVOT in PostgreSQL's dialect), and of what kind each literal is (REQ-1660), in the tree's
    order."""
    tree = sqlglot.parse_one(_STATEMENT, read="postgres")
    kinds = ["text" if n.is_string else "number" for n in tree.dfs() if isinstance(n, exp.Literal)]
    assert sorted(kinds) == ["number", "number", "text", "text"]
    blanked = tree.transform(lambda n: exp.Placeholder() if isinstance(n, exp.Literal) else n)
    said = "\x00".join([f"{_blanked_as_written(_STATEMENT)}\x00{_structure(blanked)}", *kinds])
    expected = hashlib.sha256(said.encode()).hexdigest()
    assert _shape_digest_from_tree(tree) == expected == sql_shape_digest(_STATEMENT, tree)


# -- stage 2: the governed relation's builders --------------------------------------------------------

_ROLE = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
_COLUMNS = [("id", "integer"), ("region", "varchar"), ("email", "varchar"), ("amount", "integer")]


def _gov() -> GovernanceContext:
    """``orders``: a row rule, a masked column (email) and a hidden one (amount)."""
    gov = GovernanceContext()
    gov.table_map = {"sales.orders": 1, "orders": 1}
    gov.all_columns = {1: list(_COLUMNS)}
    gov.visible_columns = {1: frozenset({"id", "region", "email"})}
    gov.masking_rules = {
        (1, "email"): (MaskingRule(mask_type=MaskType.constant, value="***"), "varchar")
    }
    gov.rls_rules = {1: "region = 'east'"}
    return gov


_GOVERNED = (
    'SELECT o.id, o.email FROM (SELECT "_provisa_source"."id" AS "id", \'***\' AS "email" '
    'FROM sales.orders AS "_provisa_source" WHERE "_provisa_source"."region" = \'east\') AS o'
)


def test_the_governed_relation_builders_copy_nothing():
    with _copies() as seen:
        apply_governance("SELECT o.id, o.email FROM sales.orders o", _gov())
    built = {
        (asker, entry): n
        for (asker, entry), n in seen.items()
        if asker == "_governed_relation" and entry in {"alias_", "select", "from_"}
    }
    assert not built, built


def test_the_governed_statement_is_unchanged():
    assert apply_governance("SELECT o.id, o.email FROM sales.orders o", _gov()) == _GOVERNED


# -- V-rule check: no copy for the retired V004 pass -------------------------------------------------


def test_validating_a_join_copies_no_whole_statement():
    tree = sqlglot.parse_one(
        "SELECT a.id FROM sales.orders a JOIN sales.orders b ON a.id = b.id", read="postgres"
    )
    with _copies() as seen:
        validate_sql(tree, CompilationContext(), _gov(), _ROLE, [], bypass_relationship_guard=True)
    whole = {k: n for k, n in seen.items() if k[0] == "_violations"}
    assert not whole, whole
