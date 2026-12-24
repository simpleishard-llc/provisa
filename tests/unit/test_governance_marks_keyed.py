# Copyright (c) 2026 Kenneth Stott
# Canary: cc8bba3c-eb41-4940-ba6c-929e405855de
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every mark governance trusts on a tree node is keyed with this process's secret (REQ-039).

A node's metadata says what governance itself put in a statement: a governed relation, a column a
row rule was folded into, a table ruled to stand, a not-null test a graph pattern implies. Each key
it is read under carries a random part of this process, as the view mark does, so no text and no
kept or pickled tree from elsewhere can carry one in: a tree holding the plain names is governed
as one holding none. A tree this process marked keeps its marks when it is copied or kept. The
computed-column mark is a comment, read from the governed statement's text, and carries the
process's key mark the same way: a comment a client writes in its place is no mark.
"""

# Requirements: REQ-039, REQ-2378

from __future__ import annotations

import ast
import pickle
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler import in_clear, params, sql_rewrite, sql_validator, stage2, write_admission
from provisa.compiler.governed_relation import OWN_IDENTIFIER, reserved_names_written
from provisa.compiler.stage2 import GovernanceContext, apply_governance, governed_tree
from provisa.core.domain_policy import is_trusted_mark
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.computed_pushdown import computed_reads
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit.test_cache_before_route import _CACHED, _OPT_IN, pipe  # noqa: F401
from tests.unit.test_cache_before_route import _PLAIN as _UNCACHED
from tests.unit.test_kept_governance import _caller, _filter_customers
from tests.unit.test_pgwire_kept_plan_serve import _planned, _slot, planning  # noqa: F401
from tests.unit.test_req_913_one_parse import GOVERNED_JOIN

#: The keys governance read its marks under before they were keyed.
_PLAIN = (
    "provisa_governed",
    "provisa_relation",
    "provisa_rule_free",
    "provisa_governed_statement",
    "provisa_admitted",
    "provisa_implied_value",
    "provisa_params",
    "provisa_rule_name",
    "provisa_session_value",
)

_ORDERS = [("id", "integer"), ("region", "varchar"), ("email", "varchar"), ("ssn", "varchar")]


def _gov() -> GovernanceContext:
    return GovernanceContext(
        rls_rules={1: "region = 'us'"},
        masking_rules={
            (1, "email"): (
                MaskingRule(mask_type=MaskType.regex, pattern=r".+@", replace="***@"),
                "varchar",
            )
        },
        visible_columns={1: frozenset({"id", "region", "email"})},
        table_map={"orders": 1},
        all_columns={1: _ORDERS},
        limit_ceiling=None,
        sample_size=None,
    )


_STATEMENTS = [
    "SELECT id, email FROM orders",
    "SELECT sub.id, sub.email FROM (SELECT id, email FROM orders) AS sub",
    "SELECT o.email FROM orders AS o WHERE o.id IN (SELECT id FROM orders)",
    "WITH w AS (SELECT id, email FROM orders) SELECT id, email FROM w",
]


def _carrying_plain_marks(sql: str, value: object) -> exp.Expr:
    tree = sqlglot.parse_one(sql, read="postgres")
    for node in tree.walk():
        for key in _PLAIN:
            node.meta[key] = value
    return tree


@pytest.mark.parametrize("sql", _STATEMENTS)
@pytest.mark.parametrize("value", [True, 1, "x"])
def test_a_tree_carrying_the_plain_marks_is_governed_as_one_carrying_none(sql, value):
    clean = apply_governance(sqlglot.parse_one(sql, read="postgres"), _gov())
    assert "'us'" in clean and "***@" in clean
    assert apply_governance(_carrying_plain_marks(sql, value), _gov()) == clean


def test_a_plain_governed_mark_on_a_derived_table_skips_no_row_rule():
    tree = sqlglot.parse_one("SELECT id FROM (SELECT id FROM orders) AS sub", read="postgres")
    tree.find(exp.Subquery).meta["provisa_governed"] = True
    assert "'us'" in apply_governance(tree, _gov())


def test_a_plain_rule_free_mark_leaves_no_table_standing():
    table = exp.to_table("s.zones")
    table.meta["provisa_rule_free"] = True
    assert not sql_rewrite._stands_free(table)


def test_a_plain_implied_value_mark_is_no_implied_test():
    tree = sqlglot.parse_one("SELECT 1 FROM t WHERE t.ssn IS NOT NULL", read="postgres")
    test = tree.find(exp.Is)
    test.meta["provisa_implied_value"] = True
    assert not sql_validator._implied_value(tree.find(exp.Column))
    assert not params.entry_statement(tree, None).implied


def test_a_plain_params_mark_carries_no_values():
    tree = sqlglot.parse_one("SELECT 1", read="postgres")
    tree.meta["provisa_params"] = [1, 2]
    assert params.params_of(tree) == []


def test_a_plain_own_identifier_mark_is_not_governances_own():
    tree = sqlglot.parse_one('SELECT "_provisa_x" FROM t', read="postgres")
    for identifier in tree.find_all(exp.Identifier):
        identifier.meta["provisa_own"] = True
    assert reserved_names_written(tree) == ["_provisa_x"]


def test_each_trusted_key_is_keyed_with_the_process_secret():
    keys = [
        stage2._GOVERNED,
        stage2._RELATION,
        sql_rewrite.RULE_FREE,
        sql_rewrite.GOVERNED_STATEMENT,
        write_admission.ADMITTED,
        params.IMPLIED_VALUE,
        params.PARAMS_META,
        OWN_IDENTIFIER,
        in_clear.IN_CLEAR,
    ]
    assert all(is_trusted_mark(k) for k in keys)
    assert not any(is_trusted_mark(k) for k in _PLAIN)
    assert len(set(keys)) == len(keys)


def test_a_tree_this_process_marked_keeps_its_marks_copied_and_pickled():
    """A kept plan is a tree this process governed: its marks still read as governance's own."""
    governed = governed_tree(sqlglot.parse_one("SELECT id FROM orders", read="postgres"), _gov())
    assert governed.meta.get(sql_rewrite.GOVERNED_STATEMENT)
    for kept in (governed.copy(), pickle.loads(pickle.dumps(governed))):
        assert kept.meta.get(sql_rewrite.GOVERNED_STATEMENT)
        assert any(stage2._relation(s) is not None for s in kept.find_all(exp.Subquery))


# --------------------------------------------------------------------------- #
# The computed-column mark (REQ-2378)                                          #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "comment",
    [
        "provisa:computed 77 guess",
        "provisa:computed zz",
        "provisa:computed x y",
        "provisa:computed 1",
    ],
)
def test_a_computed_mark_a_client_writes_is_no_mark(comment):
    sql = f"SELECT (a) /* {comment} */ AS g FROM t"
    tree = sqlglot.parse_one(sql, read="postgres")
    assert computed_reads(sql, tree) == []


def test_a_computed_mark_governance_writes_is_read():
    from provisa.transpiler.computed_pushdown import mark

    marked = mark(exp.column("a"), 7, "full_name")
    tree = exp.select(exp.alias_(marked, "full_name")).from_("t")
    sql = tree.sql(dialect="postgres")
    reads = computed_reads(sql, sqlglot.parse_one(sql, read="postgres"))
    assert [(r.table_id, r.name) for r in reads] == [(7, "full_name")]


def test_the_computed_mark_leaves_no_secret_in_text_shown():
    from provisa.core.domain_policy import without_key_marks
    from provisa.transpiler.computed_pushdown import MARKER, mark

    shown = without_key_marks(mark(exp.column("a"), 7, "c").sql(dialect="postgres"))
    assert MARKER not in shown
    assert "provisa:computed 7 c" in shown


def test_a_plain_session_value_mark_names_no_sessions_value():
    """REQ-2404: the adapter puts each caller's own value where the mark stands, so it stands only
    where governance wrote one."""
    from provisa.api.http_sql import _marked
    from provisa.pgwire._pipeline import resolve_settings

    tree = sqlglot.parse_one(
        "SELECT 1 FROM t WHERE a = 'us' AND b = current_setting('provisa.team')", read="postgres"
    )
    for literal in tree.find_all(exp.Literal):
        literal.meta["provisa_session_value"] = "team"
    resolved = resolve_settings(tree, {"team": "north"})
    assert [(name, node.name) for name, node in _marked(resolved, {"team"})] == [("team", "north")]


# --------------------------------------------------------------------------- #
# Two sessions of one role: neither is served the other's value                #
# --------------------------------------------------------------------------- #

_NORTH = {"team": "north"}
_SOUTH = {"team": "south"}


@pytest.mark.parametrize("answered_by", ["pre-key", "kept statement"])
@pytest.mark.parametrize(
    "entry",
    [
        "sql",  # POST /data/sql, pgwire and Flight SQL
        "compiled",  # Bolt
    ],
)
async def test_no_session_is_answered_from_what_was_kept_for_anothers_value(
    pipe,  # noqa: F811
    entry,
    answered_by,
    monkeypatch,
):
    """REQ-1682, REQ-1897: one text, one role, two values of the variable its row rule reads. Each
    session's plan holds its own value, and a kept answer is found by that value."""
    from provisa.compiler.rls import RLSContext

    pipe.state.rls_contexts["analyst"] = RLSContext(
        rules={pipe.state.tables[0]["id"]: "region = current_setting('provisa.team')"}
    )
    if answered_by == "kept statement":
        monkeypatch.setattr(pipe.mod, "_pre_keyed_plan", AsyncMock(return_value=None))

    async def ask(session: dict[str, str]):
        with _caller("one-user", **session):
            if entry == "sql":
                plan = await pipe.mod._govern_and_route(
                    _CACHED, "analyst", params=[7], serve_cached=True
                )
            else:
                plan = await pipe.mod._govern_and_route_compiled(
                    entry_statement(_UNCACHED, [7]),
                    "analyst",
                    state=pipe.state,
                    cache_hint=_OPT_IN,
                    serve_cached=True,
                    sdl_joins=True,
                )
            await pipe.mod._execute_plan(plan, pipe.state)
        return plan

    first, other = await ask(_NORTH), await ask(_SOUTH)
    assert first.route == other.route == Route.DIRECT, "answered from the other session's entry"
    for _ in range(2):
        for session, planned in ((_NORTH, first), (_SOUTH, other)):
            again = await ask(session)
            assert again.route == Route.CACHE
            assert again.cache_sql == planned.cache_sql
    assert "'north'" in first.sql and "'south'" not in first.sql
    assert "'south'" in other.sql and "'north'" not in other.sql


async def test_no_pgwire_session_is_served_the_plan_kept_for_anothers_value(planning):  # noqa: F811
    """REQ-2403, REQ-1682: the plan pgwire keeps whole is found by the session's values."""
    from provisa.pgwire import served_plan

    _filter_customers(planning, "region = current_setting('provisa.team')")
    with _caller("one-user", **_NORTH):
        north = await _planned(planning, GOVERNED_JOIN)
    with _caller("one-user", **_SOUTH):
        south = await _planned(planning, GOVERNED_JOIN)  # asserts that nothing is kept for it yet
    assert "'north'" in north.sql and "'south'" not in north.sql
    assert "'south'" in south.sql and "'north'" not in south.sql
    for session, planned in ((_NORTH, north), (_SOUTH, south)):
        with _caller("one-user", **session):
            again = served_plan.served(_slot(planning, GOVERNED_JOIN), "one-user", GOVERNED_JOIN)
        assert again is not None and again.sql == planned.sql


# --------------------------------------------------------------------------- #
# Guard: a new trusted mark is keyed                                           #
# --------------------------------------------------------------------------- #

_ROOT = Path(__file__).resolve().parents[2] / "provisa"
#: Translation layers: their marks shape how a statement is written for a dialect or a graph
#: pattern is lowered, on trees they build themselves, and no governance rule reads them.
_TRANSLATION = ("transpiler", "gql")


def _meta_keys(node: ast.AST) -> ast.expr | None:
    """The key expression a ``.meta`` read or write names, or None when ``node`` is none."""

    def is_meta(value: ast.expr) -> bool:
        return isinstance(value, ast.Attribute) and value.attr == "meta"

    if isinstance(node, ast.Subscript) and is_meta(node.value):
        return node.slice
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("get", "pop", "setdefault")
        and is_meta(node.func.value)
        and node.args
    ):
        return node.args[0]
    if (
        isinstance(node, ast.Compare)
        and len(node.ops) == 1
        and isinstance(node.ops[0], (ast.In, ast.NotIn))
        and is_meta(node.comparators[0])
    ):
        return node.left
    return None


def _governance_files() -> list[Path]:
    return [
        p for p in sorted(_ROOT.rglob("*.py")) if p.relative_to(_ROOT).parts[0] not in _TRANSLATION
    ]


def _resolve(module: str, tree: ast.Module, key: ast.expr) -> str:
    """The value ``key`` names in ``module``: a literal, a module constant or one imported."""
    import importlib

    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    if isinstance(key, ast.Name):
        return getattr(importlib.import_module(module), key.id)
    if isinstance(key, ast.Attribute) and isinstance(key.value, ast.Name):
        owner = getattr(importlib.import_module(module), key.value.id)
        return getattr(owner, key.attr)
    raise AssertionError(f"{module}: a .meta key {ast.unparse(key)} this guard cannot resolve")


def test_every_mark_read_outside_translation_is_keyed():
    """A mark governance reads off a tree node is keyed (REQ-039): one added with a plain key
    fails here."""
    found: dict[str, set[str]] = {}
    for path in _governance_files():
        source = path.read_text()
        if ".meta" not in source:
            continue
        tree = ast.parse(source)
        module = ".".join(("provisa", *path.relative_to(_ROOT).with_suffix("").parts))
        module = module.removesuffix(".__init__")
        for node in ast.walk(tree):
            key = _meta_keys(node)
            if key is None:
                continue
            # Imported inside a function: resolve by the name's own module.
            value = _resolve_local(module, tree, key)
            found.setdefault(value, set()).add(f"{module}:{node.lineno}")
    plain = {k: sorted(v) for k, v in found.items() if not is_trusted_mark(k)}
    assert not plain, f"marks read under a plain key: {plain}"
    assert len(found) >= 8


def _resolve_local(module: str, tree: ast.Module, key: ast.expr) -> str:
    """:func:`_resolve`, a name imported inside a function resolved from its import."""
    import importlib

    if isinstance(key, ast.Name):
        for imp in ast.walk(tree):
            if isinstance(imp, ast.ImportFrom) and imp.module:
                for alias in imp.names:
                    if (alias.asname or alias.name) == key.id:
                        return getattr(importlib.import_module(imp.module), alias.name)
    return _resolve(module, tree, key)
