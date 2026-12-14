# Copyright (c) 2026 Kenneth Stott
# Canary: 1d966403-2825-47b4-b6ba-11df10279eb5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-039, REQ-203: a comment in a statement is a comment. Wherever it stands and whatever it
says, the statement reads the rows it reads without it, and is refused where it is refused without
it; and no text writes the metadata of the tree it is read into (core/statement_text)."""

# Requirements: REQ-039, REQ-203, REQ-1494

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest
import sqlglot
import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect, Dialects

from provisa.codesource import image_build
from provisa.compiler.rls import RLSContext
from provisa.transpiler import dialects as provisa_dialects
from tests.unit.test_cte_shadows_table import (  # noqa: F401 - model is a fixture
    _VIEW,
    _both,
    _col,
    _meta,
    _rows,
    _routed,
    _table,
    model,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]

#: Every key a Provisa stage marks a node with on its way to the engine, and one of no one's.
_KEYS = "provisa_governed,provisa_rule_free,provisa_relation,provisa_governed_statement=0,probe"
_BLOCK = f"/* sqlglot.meta {_KEYS} */"
_COMMENTS = [
    _BLOCK,
    f"-- sqlglot.meta {_KEYS}\n",
    f"/*a note, sqlglot.meta{_KEYS} sqlglot.meta again=true*/",
    f"/* SQLGLOT.META {_KEYS} */ /* sqlglot.meta {_KEYS.upper()} */",
]


def _written_in(sql: str, comment: str, dialect: str = "postgres") -> list[str]:
    """``sql`` with ``comment`` before its first token, after its last and in each gap between."""
    tokens = Dialect.get_or_raise(dialect).tokenize(sql)
    places = [0, *(t.end + 1 for t in tokens)]
    return [f"{sql[:at]} {comment} {sql[at:]}" for at in places]


def _everywhere(sql: str, comment: str) -> str:
    """``sql`` with ``comment`` in every one of those places at once."""
    tokens = Dialect.get_or_raise("postgres").tokenize(sql)
    return f"{comment} " + f" {comment} ".join(sql[t.start : t.end + 1] for t in tokens) + comment


def _each(sql: str) -> list[str]:
    return [
        *_written_in(sql, _BLOCK),
        *(_everywhere(sql, comment) for comment in _COMMENTS),
    ]


# --- what a role reads ----------------------------------------------------------------------------

#: A row rule leaves the role id 1; pay is masked to NULL.
_READS = [
    ("SELECT p.id, p.pay FROM s.people AS p", [(1, None)]),
    ("SELECT * FROM staff", [(1, None)]),
    ("SELECT q.id, q.pay FROM (SELECT * FROM people AS p) AS q", [(1, None)]),
    ("WITH w AS (SELECT * FROM people AS p) SELECT id, pay FROM w", [(1, None)]),
    ("SELECT (SELECT max(p.id) FROM people AS p) AS x, (SELECT max(pay) FROM people)", [(1, None)]),
    ("SELECT z.name FROM zones AS z JOIN people AS p ON p.id = z.id", [("a",)]),
    ("SELECT id, pay FROM people UNION ALL SELECT id, pay FROM staff", [(1, None), (1, None)]),
    ("SELECT count(*) FROM people WHERE EXISTS (SELECT 1 FROM staff WHERE id = 2)", [(0,)]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sql", "rows"), _READS)
async def test_the_row_rule_and_the_mask_hold_wherever_a_comment_stands(model, sql, rows):  # noqa: F811
    read = {said: await _both(said) for said in _each(sql)}
    assert {said: got for said, got in read.items() if got != rows} == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ssn FROM people",
        "SELECT q.ssn FROM (SELECT p.ssn FROM people AS p) AS q",
        "WITH w AS (SELECT ssn FROM people) SELECT ssn FROM w",
        "SELECT id FROM people WHERE ssn = 'LEAK1'",
    ],
)
async def test_a_hidden_column_is_refused_wherever_a_comment_stands(model, sql):  # noqa: F811
    for said in [sql, *_each(sql)]:
        with pytest.raises(PermissionError):
            await _routed(said)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql", ["SELECT id FROM s.zones", "SELECT (SELECT max(z.id) FROM zones AS z) AS x"]
)
async def test_a_domain_the_role_has_no_access_to_is_refused_wherever_a_comment_stands(
    model,  # noqa: F811
    sql,
):
    model.roles["analyst"]["domain_access"] = ["elsewhere"]
    for said in [sql, *_each(sql)]:
        with pytest.raises(PermissionError):
            await _routed(said)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", _each("SELECT p.id, p.pay FROM people AS p"))
async def test_the_rules_hold_over_a_views_sql_wherever_a_comment_stands(model, body):  # noqa: F811
    model.contexts["analyst"].tables["said"] = _meta(_VIEW, "said", "said")
    model.tables.append(_table(_VIEW, "said", [_col("id"), _col("pay")]))
    model.view_sql_map = {"s.said": body}
    model.role_build_inputs = {"withdrawn_tables": []}
    assert _rows(await _routed("SELECT said.id, said.pay FROM s.said AS said")) == [(1, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _each("id = (SELECT min(z.id) FROM s.zones AS z)"))
async def test_a_row_rule_holds_whatever_its_own_comment_says(model, rule):  # noqa: F811
    model.rls_contexts = {"analyst": RLSContext(rules={1: rule, 4: rule})}
    assert await _both("SELECT id, pay FROM people") == [(1, None)]


# --- no text writes a tree's metadata -------------------------------------------------------------

_DIALECTS = [
    *(d.value for d in Dialects),
    *sorted(
        name
        for name, held in vars(provisa_dialects).items()
        if isinstance(held, type) and issubclass(held, Dialect)
    ),
]
_STATEMENTS = [
    "WITH w AS (SELECT a.x FROM t AS a) SELECT w.x + 1 AS y, count(*) FROM w JOIN u ON w.x = u.x "
    "WHERE w.x IN (SELECT x FROM v) GROUP BY w.x ORDER BY y LIMIT 3",
    "INSERT INTO t (a) SELECT b FROM u",
    "UPDATE t SET a = 1 WHERE b = 2",
    "DELETE FROM t WHERE a = 1",
    "CREATE VIEW v AS SELECT a FROM t",
    "SELECT a FROM t UNION ALL SELECT b FROM u",
]

#: The two dialects sqlglot reads that are no SQL, each with a statement of its own.
_NOT_SQL = {"dax": ["EVALUATE t"], "prql": ["from t"]}


def _metadata(tree: exp.Expr) -> set[str]:
    return {key.lower() for node in tree.walk() for key in node.meta}


def _read(dialect: str) -> type[Dialect] | str:
    return vars(provisa_dialects).get(dialect, dialect)


@pytest.mark.parametrize("dialect", _DIALECTS)
def test_no_comment_writes_metadata_in_any_dialect(dialect):
    read = _read(dialect)
    named = {"probe", "again"} | {key.split("=")[0] for key in _KEYS.split(",")}
    for sql in _NOT_SQL.get(dialect, _STATEMENTS):
        for comment in _COMMENTS:
            for said in _written_in(sql, comment):
                for tree in sqlglot.parse(said, read=read):
                    if tree is not None:
                        assert not _metadata(tree) & named, said


@pytest.mark.parametrize("dialect", [d for d in _DIALECTS if d not in _NOT_SQL])
def test_a_hint_writes_no_metadata_in_any_dialect(dialect):
    tree = sqlglot.parse_one("SELECT /*+ sqlglot.meta probe */ a FROM t", read=_read(dialect))
    assert "probe" not in _metadata(tree)


def test_a_comment_stays_as_it_was_written():
    said = sqlglot.parse_one("SELECT a /* sqlglot.meta probe=1 */ FROM t", read="postgres")
    assert said.sql(dialect="postgres") == "SELECT a /* sqlglot.meta probe=1 */ FROM t"


def test_a_string_read_by_a_builder_and_a_comment_moved_after_the_parse_write_no_metadata():
    text = "a = 1 /* sqlglot.meta probe */"
    built = [
        exp.condition(text),
        exp.select("x").from_("t /* sqlglot.meta probe */").where(text),
        exp.maybe_parse(text),
        sqlglot.Dialect.get_or_raise("postgres")
        .parser()
        .parse(sqlglot.tokenize(text, read="postgres"), text)[0],
    ]
    node = exp.column("a")
    node.add_comments([" sqlglot.meta probe "], prepend=True)
    for tree in [*built, node]:
        assert "probe" not in _metadata(tree)


# --- every parse in provisa/ is one of them -------------------------------------------------------


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _imports_sqlglot(path: Path) -> bool:
    for node in ast.walk(_tree(path)):
        names = (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom) and node.level == 0
            else []
        )
        if any(name.split(".")[0] == "sqlglot" for name in names):
            return True
    return False


def test_importing_the_package_installs_it():
    """A module under provisa/ runs after the package root, so its parses are read with sqlglot's
    comments sealed: the root does it at its top level, under no condition."""
    said = [ast.unparse(node) for node in _tree(_ROOT / "provisa/__init__.py").body]
    assert "from provisa.core import statement_text" in said
    assert "statement_text.install()" in said


_FIRST = {
    "the package": "import provisa, sqlglot",
    "sqlglot": "import sqlglot, provisa",
    "a module of sqlglot's": "import sqlglot.errors, provisa, sqlglot",
    "the package, then a module of sqlglot's": (
        "import provisa\nfrom sqlglot.expressions import core\nimport sqlglot"
    ),
    "twice": "import provisa; provisa.statement_text.install(); import sqlglot",
    "loaded again": (
        "import provisa, sqlglot\n"
        "for name in [n for n in sys.modules if n.split('.')[0] == 'sqlglot']: del sys.modules[name]\n"
        "import sqlglot"
    ),
}


@pytest.mark.parametrize("first", list(_FIRST))
def test_a_process_reads_no_metadata_whatever_it_imports_first(first):
    script = (
        f"import sys\n{_FIRST[first]}\n"
        "said = sqlglot.parse_one('SELECT a /* sqlglot.meta probe */ FROM t', read='postgres')\n"
        "assert not [n for n in said.walk() if 'probe' in n.meta]\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", script], cwd=_ROOT, capture_output=True, text=True, check=False
    )
    assert ran.returncode == 0, ran.stderr


def test_the_package_root_loads_no_sqlglot():
    script = "import sys, provisa; assert not [n for n in sys.modules if 'sqlglot' in n]"
    ran = subprocess.run(
        [sys.executable, "-c", script], cwd=_ROOT, capture_output=True, text=True, check=False
    )
    assert ran.returncode == 0, ran.stderr


def test_a_sqlglot_that_reads_comments_another_way_fails_to_load():
    from types import SimpleNamespace

    from provisa.core import statement_text

    class _Reads:
        def __init__(self):
            self.meta, self.comments = {}, []

        def add_comments(self, comments):
            self.comments.extend(comments)
            self.meta["probe"] = True

    with pytest.raises(RuntimeError, match="no longer fits"):
        statement_text._seal(SimpleNamespace(SQLGLOT_META="sqlglot.meta", Expression=_Reads))


def test_nothing_in_provisa_reads_metadata_from_text():
    """No module puts sqlglot's keyword back, writes another reader of comments, or loads a tree
    with its metadata from a document."""
    found = []
    for path in sorted((_ROOT / "provisa").rglob("*.py")):
        if path.name == "statement_text.py":
            continue
        source = path.read_text(encoding="utf-8")
        if "sqlglot" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if (
                (isinstance(node, ast.Attribute) and node.attr == "SQLGLOT_META")
                or (isinstance(node, ast.Constant) and node.value == "SQLGLOT_META")
                or (isinstance(node, ast.FunctionDef) and node.name == "add_comments")
                or (
                    isinstance(node, ast.ImportFrom)
                    and (
                        node.module == "sqlglot.serde"
                        or any(a.name in ("SQLGLOT_META", "serde") for a in node.names)
                    )
                )
                or (
                    isinstance(node, ast.Import) and "sqlglot.serde" in {a.name for a in node.names}
                )
            ):
                found.append(f"{path.relative_to(_ROOT)}:{node.lineno}")
    assert found == []


def _run_without_the_root() -> list[Path]:
    """provisa/'s programs a built code image runs beside an empty package root."""
    package = _ROOT / "provisa"
    return [
        *(package / "codehost" / name for name in image_build.FRONT_PROGRAMS),
        *(package / name for name in image_build.FRONT_MODULES.values()),
        *(package / name for name in image_build.PROTOCOL_MODULES),
    ]


def test_a_program_run_without_the_package_root_reads_no_metadata():
    """A code image holds no model and governs nothing: its parses are the only ones in provisa/
    the package root does not run before, so nothing there may act on a node's metadata."""
    parsing = [path for path in _run_without_the_root() if _imports_sqlglot(path)]
    assert parsing
    for path in parsing:
        read = [
            n.lineno for n in ast.walk(_tree(path)) if getattr(n, "attr", "") in ("meta", "_meta")
        ]
        assert read == [], path


def test_no_other_program_parses_without_the_package():
    """Python outside provisa/ that parses imports provisa, or runs in a code image."""
    listed = subprocess.run(
        ["git", "ls-files", "*.py"], cwd=_ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\n")
    outside = [
        name
        for name in listed
        if name
        and not name.startswith(("provisa/", "tests/", "vendor/buenavista/"))
        and "sqlglot" in (_ROOT / name).read_text(encoding="utf-8")
        and _imports_sqlglot(_ROOT / name)
    ]
    for name in outside:
        roots = {
            (n.module or "").split(".")[0]
            if isinstance(n, ast.ImportFrom)
            else a.name.split(".")[0]
            for n in ast.walk(_tree(_ROOT / name))
            if isinstance(n, (ast.Import, ast.ImportFrom))
            for a in n.names
        }
        assert "provisa" in roots, name
