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

from provisa.compiler import (
    in_clear,
    params,
    sql_rewrite,
    sql_validator,
    stage2,
    untold_names,
    write_admission,
)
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
    "provisa_hidden_table",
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


def test_a_plain_hidden_table_mark_hides_no_table():
    """REQ-2153: the audit records the table a hidden name was written for, as governance marked it."""
    tree = sqlglot.parse_one("SELECT id FROM sales.orders", read="postgres")
    table = tree.find(exp.Table)
    table.meta["provisa_hidden_table"] = 7
    assert untold_names.hidden_table(table) is None
    assert not untold_names.hides_untold(tree)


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
        untold_names._HIDDEN,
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


def _governance_files() -> list[Path]:
    return [
        p for p in sorted(_ROOT.rglob("*.py")) if p.relative_to(_ROOT).parts[0] not in _TRANSLATION
    ]


#: ``.meta`` that is not a tree node's metadata, each with why: what is read off it is no mark.
_NOT_A_NODE = {
    ("provisa.entities.text.matcher", "self._nlp.meta"): (
        "the spaCy model's own description (its name and version), read for a fingerprint"
    ),
}
#: Methods that read a node's metadata by the key they are given first (or as ``key=``).
_KEYED_READS = ("get", "pop", "setdefault")
#: Methods that read or write keys of a node's metadata the guard cannot name.
_WHOLE_READS = ("items", "keys", "values", "copy", "update", "popitem")

_Function = ast.FunctionDef | ast.AsyncFunctionDef


class _Module:
    """One module's tree, each node's enclosing function and each function's names for ``.meta``."""

    def __init__(self, name: str, source: str) -> None:
        self.name = name
        self.tree = ast.parse(source)
        self.scope: dict[ast.AST, _Function | None] = {}
        self.methods: set[_Function] = set()
        self._enter(self.tree, None)
        self.aliases: dict[_Function | None, set[str]] = {}
        for node, scope in self.scope.items():
            for target, value in _bindings(node):
                if self.is_meta(value, scope) and isinstance(target, ast.Name):
                    self.aliases.setdefault(scope, set()).add(target.id)

    def _enter(self, node: ast.AST, scope: _Function | None) -> None:
        for child in ast.iter_child_nodes(node):
            self.scope[child] = scope
            if isinstance(node, ast.ClassDef) and isinstance(child, _Function):
                self.methods.add(child)
            self._enter(child, child if isinstance(child, _Function) else scope)

    def is_meta(self, value: ast.expr, scope: _Function | None) -> bool:
        """Whether ``value`` is a node's metadata: ``x.meta``, ``getattr(x, "meta")`` or a name
        this scope bound to one."""
        if isinstance(value, ast.NamedExpr):
            return self.is_meta(value.value, scope)
        if isinstance(value, ast.Attribute) and value.attr == "meta":
            return (self.name, ast.unparse(value)) not in _NOT_A_NODE
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "getattr"
            and len(value.args) >= 2
            and isinstance(value.args[1], ast.Constant)
            and value.args[1].value == "meta"
        ):
            return True
        if not isinstance(value, ast.Name):
            return False
        while True:  # a name bound in this function or one it is nested in
            if value.id in self.aliases.get(scope, set()):
                return True
            if scope is None:
                return False
            scope = self.scope[scope]

    def keys_read(self, node: ast.AST) -> list[ast.expr]:
        """The key expressions ``node`` reads or writes a node's metadata under. Raises when it
        reads every key."""
        scope = self.scope.get(node)
        if isinstance(node, ast.Subscript) and self.is_meta(node.value, scope):
            return [node.slice]
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            return [
                sides[i]
                for i, op in enumerate(node.ops)
                if isinstance(op, (ast.In, ast.NotIn)) and self.is_meta(sides[i + 1], scope)
            ]
        if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)) and self.is_meta(
            node.iter, scope
        ):
            raise AssertionError(f"{self.name}:{_line(node)}: reads every key, cannot name them")
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            return []
        method, owner = node.func.attr, node.func.value
        if method == "meta_get" or (method in _KEYED_READS and self.is_meta(owner, scope)):
            key = _argument(node, 0, "key", self.name)
            if key is None:
                raise AssertionError(f"{self.name}:{node.lineno}: a .meta read with no key named")
            return [key]
        if method in _WHOLE_READS and self.is_meta(owner, scope):
            raise AssertionError(f"{self.name}:{node.lineno}: names keys this guard cannot name")
        return []


def _bindings(node: ast.AST) -> list[tuple[ast.expr, ast.expr]]:
    """Each (name, value) ``node`` binds: an assignment, element by element, or a walrus."""
    if isinstance(node, ast.NamedExpr):
        return [(node.target, node.value)]
    if isinstance(node, ast.AnnAssign):
        return [] if node.value is None else [(node.target, node.value)]
    if not isinstance(node, ast.Assign):
        return []
    pairs = []
    for target in node.targets:
        if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
            pairs += list(zip(target.elts, node.value.elts, strict=False))
        else:
            pairs.append((target, node.value))
    return pairs


def _line(node: ast.AST) -> int:
    return getattr(node, "lineno", 0) or getattr(getattr(node, "target", None), "lineno", 0)


def _argument(call: ast.Call, index: int | None, keyword: str, module: str) -> ast.expr | None:
    """The argument ``call`` passes at ``index`` (None: keyword only) or as ``keyword``; None
    when it passes none. Raises when ``*args`` or ``**kwargs`` may carry it."""
    unnamed = AssertionError(f"{module}:{call.lineno}: a .meta key this guard cannot name")
    if index is not None:
        if any(isinstance(a, ast.Starred) for a in call.args[: index + 1]):
            raise unnamed
        if len(call.args) > index:
            return call.args[index]
    for passed in call.keywords:
        if passed.arg == keyword:
            return passed.value
    if any(passed.arg is None for passed in call.keywords) or (
        index is not None and any(isinstance(a, ast.Starred) for a in call.args)
    ):
        raise unnamed
    return None


class _Marks:
    """Every key a node's metadata is read or written under in a set of modules."""

    def __init__(self, sources: dict[str, str]) -> None:
        self.modules = [_Module(name, source) for name, source in sources.items()]

    def found(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for module in self.modules:
            for node in module.scope:
                for key in module.keys_read(node):
                    for value in self.resolve(module, key, frozenset()):
                        found.setdefault(value, set()).add(f"{module.name}:{node.lineno}")
        return found

    def resolve(self, module: _Module, key: ast.expr, seen: frozenset) -> set[str]:
        """The values ``key`` names: a literal, a constant of its module or one imported, or a
        parameter, by what each caller passes for it."""
        import importlib

        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return {key.value}
        scope = module.scope.get(key)
        if isinstance(key, ast.Name):
            if scope is not None and key.id in _parameters(scope, module):
                return self._passed(module, scope, key.id, seen)
            for node in module.tree.body:
                for target, value in _bindings(node):
                    if isinstance(target, ast.Name) and target.id == key.id:
                        if isinstance(value, ast.Constant) and isinstance(value.value, str):
                            return {value.value}
            for imp in ast.walk(module.tree):
                if isinstance(imp, ast.ImportFrom) and imp.module:
                    for alias in imp.names:
                        if (alias.asname or alias.name) == key.id:
                            return {getattr(importlib.import_module(imp.module), alias.name)}
            return {getattr(importlib.import_module(module.name), key.id)}
        if isinstance(key, ast.Attribute) and isinstance(key.value, ast.Name):
            owner = getattr(importlib.import_module(module.name), key.value.id)
            return {getattr(owner, key.attr)}
        raise AssertionError(
            f"{module.name}:{key.lineno}: a .meta key {ast.unparse(key)} this guard cannot name"
        )

    def _passed(self, module: _Module, function: _Function, name: str, seen: frozenset) -> set[str]:
        """The values each call of ``function`` passes for its parameter ``name``."""
        if (module.name, function.name, name) in seen:
            return set()
        seen = seen | {(module.name, function.name, name)}
        names = _parameters(function, module)
        keyword_only = {a.arg for a in function.args.kwonlyargs}
        index = None if name in keyword_only else names.index(name)
        positional = [*function.args.posonlyargs, *function.args.args]
        defaults = dict(
            zip(
                [a.arg for a in positional][len(positional) - len(function.args.defaults) :],
                function.args.defaults,
                strict=True,
            )
        )
        values: set[str] = set()
        calls = 0
        for caller in self.modules:
            called = {function.name} | _imported_as(caller, function.name)
            for node in caller.scope:
                if not isinstance(node, ast.Call) or _called(node) not in called:
                    continue
                calls += 1
                passed = _argument(node, index, name, caller.name)
                if passed is not None:
                    values |= self.resolve(caller, passed, seen)
                elif name in defaults:  # the call passes none: the parameter's default is read
                    values |= self.resolve(module, defaults[name], seen)
                else:
                    raise AssertionError(f"{caller.name}:{node.lineno}: passes no {name}")
        if not calls:
            raise AssertionError(
                f"{module.name}:{function.lineno}: {function.name}({name}) reads a .meta key no "
                "caller names: this guard cannot name it"
            )
        return values


def _parameters(function: _Function, module: _Module) -> list[str]:
    """``function``'s positional and keyword parameters, as a caller passes them."""
    names = [a.arg for a in (*function.args.posonlyargs, *function.args.args)]
    if function in module.methods and names and names[0] in ("self", "cls"):
        names = names[1:]
    return names + [a.arg for a in function.args.kwonlyargs]


def _imported_as(module: _Module, name: str) -> set[str]:
    """The other names ``module`` imports a function named ``name`` under."""
    return {
        alias.asname
        for imp in ast.walk(module.tree)
        if isinstance(imp, ast.ImportFrom)
        for alias in imp.names
        if alias.name == name and alias.asname
    }


def _called(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _module_of(path: Path) -> str:
    module = ".".join(("provisa", *path.relative_to(_ROOT).with_suffix("").parts))
    return module.removesuffix(".__init__")


def _marks_read(sources: dict[str, str]) -> dict[str, set[str]]:
    """Each key a node's metadata is read or written under in ``sources`` (module name to its
    text), with the places it is named at."""
    return _Marks(sources).found()


def test_every_mark_read_outside_translation_is_keyed():
    """A mark governance reads off a tree node is keyed (REQ-039): one added with a plain key
    fails here."""
    found = _marks_read({_module_of(p): p.read_text() for p in _governance_files()})
    plain = {k: sorted(v) for k, v in found.items() if not is_trusted_mark(k)}
    assert not plain, f"marks read under a plain key: {plain}"
    assert len(found) >= 8


#: One plain mark planted in each way a node's metadata is read: the guard names each.
_PLANTED = {
    "subscript": "def f(node):\n    return node.meta['provisa_planted']\n",
    "get": "def f(node):\n    return node.meta.get('provisa_planted')\n",
    "pop": "def f(node):\n    return node.meta.pop('provisa_planted', None)\n",
    "setdefault": "def f(node):\n    return node.meta.setdefault('provisa_planted', 1)\n",
    "in": "def f(node):\n    return 'provisa_planted' in node.meta\n",
    "not in": "def f(node):\n    return 'provisa_planted' not in node.meta\n",
    "written": "def f(node):\n    node.meta['provisa_planted'] = True\n",
    "meta_get": "def f(node):\n    return node.meta_get('provisa_planted')\n",
    "meta_get by keyword": "def f(node):\n    return node.meta_get(key='provisa_planted')\n",
    "module constant": "KEY = 'provisa_planted'\n\ndef f(node):\n    return node.meta_get(KEY)\n",
    "constant passed on": (
        "def _read(node, key):\n    return node.meta.get(key)\n\n"
        "def f(node):\n    return _read(node, 'provisa_planted')\n"
    ),
    "constant passed on by keyword": (
        "def _read(node, key=None):\n    return node.meta_get(key)\n\n"
        "def f(node):\n    return _read(node, key='provisa_planted')\n"
    ),
    "default passed on": (
        "def _read(node, key='provisa_planted'):\n    return key in node.meta\n\n"
        "def f(node):\n    return _read(node)\n"
    ),
    "method passed on": (
        "class C:\n    def _read(self, node, key):\n        return node.meta[key]\n\n"
        "    def f(self, node):\n        return self._read(node, 'provisa_planted')\n"
    ),
    "meta named": "def f(node):\n    meta = node.meta\n    return meta['provisa_planted']\n",
    "meta named by walrus": (
        "def f(node):\n    return (meta := node.meta).get('provisa_planted')\n"
    ),
    "getattr": "def f(node):\n    return getattr(node, 'meta').get('provisa_planted')\n",
    "meta named with a type": (
        "def f(node):\n    meta: dict = node.meta\n    return meta['provisa_planted']\n"
    ),
    "meta named outside a nested function": (
        "def f(node):\n    meta = node.meta\n\n"
        "    def g():\n        return meta.get('provisa_planted')\n\n    return g()\n"
    ),
}
#: A helper read from another module under another name: two modules, two callers.
_PLANTED_ACROSS = {
    "provisa.helper": (
        "def _read(node, key):\n    return node.meta.get(key)\n\n"
        "def g(node):\n    return _read(node, 'provisa_other')\n"
    ),
    "provisa.planted": (
        "from provisa.helper import _read as read\n\n"
        "def f(node):\n    return read(node, 'provisa_planted')\n"
    ),
}


@pytest.mark.parametrize("way", sorted(_PLANTED))
def test_a_plain_mark_planted_each_way_is_found(way):
    found = _marks_read({"provisa.planted": _PLANTED[way]})
    assert "provisa_planted" in found, f"{way}: not seen ({sorted(found)})"


def test_a_plain_mark_passed_to_a_helper_imported_under_another_name_is_found():
    assert "provisa_planted" in _marks_read(_PLANTED_ACROSS)


@pytest.mark.parametrize(
    "source",
    [
        "def f(node):\n    return list(node.meta.items())\n",
        "def f(node):\n    return [k for k in node.meta]\n",
        "def f(node, key):\n    return node.meta_get(key)\n",
        "def f(node, mark):\n    return node.meta.get(mark())\n",
        "def f(node, marks):\n    node.meta.update(marks)\n",
        "def f(node):\n    return node.meta.popitem()\n",
        (
            "def _read(node, key='provisa_keyed'):\n    return node.meta_get(key)\n\n"
            "def f(node, opts):\n    return _read(node, **opts)\n"
        ),
        (
            "def _read(node, key='provisa_keyed'):\n    return node.meta_get(key)\n\n"
            "def f(args):\n    return _read(*args)\n"
        ),
    ],
)
def test_a_read_whose_key_the_guard_cannot_name_fails(source):
    """A read of every key, or of a key no caller names, is never passed as keyed."""
    with pytest.raises(AssertionError, match="cannot"):
        _marks_read({"provisa.planted": source})


def test_a_keyed_mark_passed_on_is_keyed():
    source = (
        "from provisa.pgwire._pipeline import SESSION_VALUE\n\n"
        "def _read(node, key):\n    return node.meta_get(key)\n\n"
        "def f(node):\n    return _read(node, SESSION_VALUE)\n"
    )
    assert all(is_trusted_mark(k) for k in _marks_read({"provisa.planted": source}))
    assert _marks_read({"provisa.planted": source})


def test_each_exemption_names_a_node_meta_the_guard_reads_and_why():
    """An exemption that no longer matches a ``.meta`` read, or gives no reason, fails here."""
    sources = {_module_of(p): p.read_text() for p in _governance_files()}
    for (module, owner), why in _NOT_A_NODE.items():
        assert why.strip(), f"{module}: {owner} is exempt with no reason"
        assert owner in sources[module], f"{module}: no longer reads {owner}"
