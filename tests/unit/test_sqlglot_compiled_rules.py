# Copyright (c) 2026 Kenneth Stott
# Canary: de20a9ad-f550-4c80-8a7d-6465c9537427
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2242, REQ-2403: what sqlglot's compiled build (scripts/build_sqlglot_compiled.py, mypyc)
refuses, held to on the plain build: an interpreted subclass of a compiled class, a compiled
subclass of an interpreted one, a weak reference to a tree, and an error level named by its string.

REQ-2404: the modules that build compiles pass ruff's annotation rules, and no other is held to
them."""

# Requirements: REQ-2242, REQ-2403, REQ-2404

from __future__ import annotations

import ast
import configparser
import importlib
import importlib.util
import shlex
import shutil
import subprocess
import sys
import weakref
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlglot
import yaml
from sqlglot import exp
from sqlglot.parser import Parser
from sqlglot.tokenizer_core import TokenizerCore

from provisa.compiler.nf_extractor import kept_table_names
from provisa.mv.aggregate_catalog import shape_of
from provisa.mv.models import MVDefinition
from provisa.transpiler.bind_style import DIALECT
from provisa.transpiler.kept_on_tree import kept_on
from provisa.transpiler.transpile import Lowered

_ROOT = Path(__file__).resolve().parents[2]
#: sqlglot's classes that its compiled build compiles and that Provisa may subclass only there.
_COMPILED_BASES = (exp.Expr, Parser, TokenizerCore)


def _build_script() -> ModuleType:
    path = _ROOT / "scripts" / "build_sqlglot_compiled.py"
    spec = importlib.util.spec_from_file_location("build_sqlglot_compiled", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SCRIPT = _build_script()
_COMPILED = [_ROOT / path for path in _SCRIPT.PROVISA_COMPILED]
_COMPILED_MODULES = [".".join(p.relative_to(_ROOT).with_suffix("").parts) for p in _COMPILED]


def _imported(tree: ast.Module) -> dict[str, str]:
    """Each name a module imports, at any level, to the dotted path it stands for."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                names[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _resolved(dotted: str) -> Any:
    """The object ``dotted`` names in sqlglot or a compiled Provisa module; None for any other."""
    first, *rest = dotted.split(".")
    if first != "sqlglot" and not any(dotted.startswith(m + ".") for m in _COMPILED_MODULES):
        return None
    found: Any = importlib.import_module(first)
    path = first
    for part in rest:
        path = f"{path}.{part}"
        if not hasattr(found, part):
            importlib.import_module(path)
        found = getattr(found, part)
    return found


def _bases(path: Path) -> list[tuple[str, type]]:
    """``path``'s classes with each base of theirs that is sqlglot's or a compiled one."""
    tree = ast.parse(path.read_text())
    names = _imported(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for base in node.bases:
            head, _, rest = ast.unparse(base).partition(".")
            if head not in names:
                continue
            cls = _resolved(names[head] + ("." + rest if rest else ""))
            if isinstance(cls, type):
                found.append((f"{path.relative_to(_ROOT)}: {node.name}", cls))
    return found


def test_a_subclass_of_a_compiled_sqlglot_class_is_compiled_with_it() -> None:
    """Anywhere else its import, or its first instance, raises ``interpreted classes cannot
    inherit from compiled``: in a test as in Provisa, as CI runs the unit suite on the build."""
    refused = [
        where
        for path in sorted([*(_ROOT / "provisa").rglob("*.py"), *(_ROOT / "tests").rglob("*.py")])
        if path not in _COMPILED
        for where, base in _bases(path)
        if issubclass(base, _COMPILED_BASES)
    ]
    assert refused == []


def test_a_compiled_class_has_only_compiled_bases() -> None:
    """sqlglot's Tokenizer is interpreted and has ``__slots__``: a compiled subclass's import
    raises ``mypyc classes can't have __slots__``."""
    bases = [found for path in _COMPILED for found in _bases(path)]
    assert bases
    assert [where for where, base in bases if not issubclass(base, _COMPILED_BASES)] == []


def _string_error_levels(source: str) -> list[int]:
    """The line of each error level ``source`` passes by keyword as a string."""
    return [
        keyword.value.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg in ("error_level", "unsupported_level")
        and isinstance(keyword.value, ast.Constant)
        and isinstance(keyword.value.value, str)
    ]


def test_an_error_level_is_sqlglots_member_not_its_name() -> None:
    """sqlglot as Python takes any value there; compiled it raises ``ErrorLevel or None object
    expected; got str``."""
    assert _string_error_levels(
        'parse(s, error_level="ignore")\nt.sql(unsupported_level="raise")'
    ) == [
        1,
        2,
    ]
    assert _string_error_levels("parse(s, error_level=ErrorLevel.IGNORE)") == []
    named = [
        f"{path.relative_to(_ROOT)}:{line}"
        for top in ("provisa", "scripts")
        for path in sorted((_ROOT / top).rglob("*.py"))
        for line in _string_error_levels(path.read_text())
    ]
    assert named == []


@pytest.fixture
def no_weak_reference_to_a_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tree refuses a weak reference, as a mypyc class does; weakref's own collections and
    ``finalize`` make theirs through the same name."""
    real = weakref.ref

    class Refusing(real):  # type: ignore[valid-type,misc]
        def __new__(cls, target: object, *args: object) -> Any:  # object-ok: any referent
            if isinstance(target, exp.Expr):
                raise TypeError(f"cannot create weak reference to '{type(target).__name__}' object")
            return super().__new__(cls, target, *args)

    monkeypatch.setattr(weakref, "ref", Refusing)


def _tree(sql: str, dialect: str = "postgres") -> exp.Expr:
    tree = sqlglot.parse_one(sql, read=dialect)
    assert isinstance(tree, exp.Expr)
    return tree


@pytest.mark.usefixtures("no_weak_reference_to_a_tree")
def test_a_kept_statement_is_written_with_no_weak_reference() -> None:
    tree = _tree("SELECT a FROM t WHERE b = $1", "duckdb")
    assert Lowered(tree, "duckdb").bound(DIALECT, ["x"]).values == ("x",)


@pytest.mark.usefixtures("no_weak_reference_to_a_tree")
def test_a_kept_statements_tables_are_read_with_no_weak_reference() -> None:
    assert kept_table_names(_tree("SELECT a FROM t")) == ("t",)


@pytest.mark.usefixtures("no_weak_reference_to_a_tree")
def test_a_views_shape_is_worked_out_once_with_no_weak_reference() -> None:
    view = MVDefinition(
        id="v",
        source_tables=["t"],
        target_catalog="c",
        target_schema="s",
        sql='SELECT a, SUM(b) AS total FROM "c"."s"."t" GROUP BY a',
    )
    shape = shape_of(view)
    assert shape is not None and shape.measures == {("sum", "b"): "total"}
    assert shape_of(view) is shape


def test_what_is_held_on_a_tree_is_not_on_its_copy() -> None:
    """A stage changes its own copy of a kept statement, which starts with nothing held."""
    tree = _tree("SELECT a FROM t")
    tree.meta["mark"] = 1
    assert kept_table_names(tree) == ("t",)
    copy = tree.copy()
    assert copy.meta["mark"] == 1
    assert kept_on(copy) == {}
    table = copy.find(exp.Table)
    assert table is not None
    table.set("this", exp.to_identifier("u"))
    assert (kept_table_names(copy), kept_table_names(tree)) == (("u",), ("t",))


def test_a_tree_may_be_copied_while_another_thread_first_holds_something_on_it() -> None:
    """``copy`` reads the node's ``meta``; a dict that grew while it was read would raise."""
    tree = _tree("SELECT a FROM t")
    tree.meta["mark"] = 1
    reading = iter(tree.meta.items())
    kept_on(tree)["k"] = 2
    assert list(reading) == [("mark", 1)]
    assert kept_on(tree) == {"k": 2}


def test_the_build_makes_a_generators_settings_its_classs(tmp_path: Path) -> None:
    """mypyc keeps a setting not declared the class's in the instance, where compiled code reads
    sqlglot's value whatever an interpreted subclass sets: Db2's FETCH FIRST was written LIMIT."""
    (tmp_path / "generators").mkdir()
    (tmp_path / "generator.py").write_text(
        "from __future__ import annotations\nimport typing as t\n\n"
        'OUTSIDE = 1\n\nclass Generator:\n    LIMIT_FETCH = "ALL"\n    SIZE: bool | None = None\n'
        "    KEPT: t.ClassVar[dict[str, str]] = {}\n\n    def sql(self):\n        LOCAL = 1\n"
    )
    assert _SCRIPT._generators_allow_subclasses(tmp_path) == 1
    written = (tmp_path / "generator.py").read_text()
    assert '    LIMIT_FETCH: _ClassVar = "ALL"\n' in written
    assert "    SIZE: _ClassVar[bool | None] = None\n" in written
    assert "    KEPT: t.ClassVar[dict[str, str]] = {}\n" in written
    assert "\nOUTSIDE = 1\n" in written and "        LOCAL = 1\n" in written
    compile(written, "generator.py", "exec")


def test_the_build_declares_that_a_built_call_may_be_any_node(tmp_path: Path) -> None:
    """``exp.func("mod", ...)`` answers a Mod, which is no Func: mypyc refuses the declared one."""
    assert not isinstance(exp.func("mod", "a", "b", dialect="postgres"), exp.Func)
    path = tmp_path / "expressions" / "builders.py"
    path.parent.mkdir()
    path.write_text(f"{_SCRIPT._FUNC}Func:\n    ...\n")
    _SCRIPT._func_answers_any_node(tmp_path)
    assert path.read_text() == f"{_SCRIPT._FUNC}Expr:\n    ...\n"
    with pytest.raises(SystemExit, match="exp.func is not declared as this script expects"):
        _SCRIPT._func_answers_any_node(tmp_path)


def test_the_build_declares_that_a_connector_may_answer_any_node(tmp_path: Path) -> None:
    """``and_`` of one operand answers that operand: ``select.where(subquery)``, which a DuckDB
    MERGE's check is written with, was refused as no Condition. Read from the installed sqlglot,
    so a release that declares them otherwise fails here and not in the night's build."""
    alone = exp.Subquery(this=exp.select("a"))
    assert not isinstance(alone, exp.Condition)
    assert [type(f(alone)) for f in (exp.and_, exp.or_, exp.xor)] == [exp.Subquery] * 3
    path = tmp_path / "expressions" / "core.py"
    path.parent.mkdir()
    shutil.copy(Path(sqlglot.__file__).parent / "expressions" / "core.py", path)
    _SCRIPT._connectors_answer_any_node(tmp_path)
    declared = {
        node.name: ast.unparse(node.returns)
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.FunctionDef) and node.returns is not None
    }
    assert [declared[name] for name in ("and_", "or_", "xor")] == ["Expr"] * 3
    assert "cast(Condition" not in path.read_text()
    with pytest.raises(SystemExit, match="and_, or_ and xor are not declared"):
        _SCRIPT._connectors_answer_any_node(tmp_path)


def test_the_build_reads_an_imported_stub_for_its_types_only(tmp_path: Path) -> None:
    """mypy reports what it finds in an imported stub unless told to follow stubs as it follows
    sources: protoc's FlightSql_pb2.pyi, imported far below the parsers, failed every build."""
    _SCRIPT._write_setup(tmp_path, ["provisa/compiled.py"])
    setup = ast.parse((tmp_path / "setup.py").read_text())
    calls = [node for node in ast.walk(setup) if isinstance(node, ast.Call)]
    [mypycify] = [c for c in calls if isinstance(c.func, ast.Name) and c.func.id == "mypycify"]
    source, config = ast.literal_eval(mypycify.args[0])
    assert source == "provisa/compiled.py"
    settings = configparser.ConfigParser()
    settings.read_string((tmp_path / config.removeprefix("--config-file=")).read_text())
    assert settings["mypy"]["follow_imports"] == "silent"
    assert settings["mypy"].getboolean("follow_imports_for_stubs") is True


_CHECK = ["scripts/build_sqlglot_compiled.py", "--check-annotations"]
_UNTYPED = (
    "from typing import Any\n\n\ndef answers(node):\n    return node\n\n\n"
    "def takes(node: Any) -> None:  # noqa: ANN401\n    del node\n"
)


def _checkout(root: Path, sources: dict[str, str]) -> Path:
    """A checkout of this one's ruff settings and ``sources``, each module at its own path."""
    shutil.copy(_ROOT / "pyproject.toml", root)
    for module, source in sources.items():
        path = root / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    return root


def test_the_compiled_modules_are_fully_typed() -> None:
    assert _SCRIPT.check_annotations(_ROOT) == 0


@pytest.mark.parametrize("untyped", [*_SCRIPT.PROVISA_COMPILED, "provisa/transpiler/added.py"])
def test_a_module_compiled_is_a_module_held_to_the_annotation_rules(
    untyped: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Each module of the build's list, one added to it included; a noqa excuses none."""
    compiled = [*dict.fromkeys([*_SCRIPT.PROVISA_COMPILED, untyped])]
    monkeypatch.setattr(_SCRIPT, "PROVISA_COMPILED", compiled)
    root = _checkout(tmp_path, {module: "" for module in compiled} | {untyped: _UNTYPED})
    assert _SCRIPT.check_annotations(root) != 0
    written = capfd.readouterr().out
    assert untyped in written
    assert [rule for rule in ("ANN001", "ANN201", "ANN401") if rule not in written] == []


def test_a_module_not_compiled_is_not_held_to_the_annotation_rules(tmp_path: Path) -> None:
    other = "provisa/transpiler/other.py"
    sources = {module: "" for module in _SCRIPT.PROVISA_COMPILED} | {other: _UNTYPED}
    root = _checkout(tmp_path, sources)
    assert _SCRIPT.check_annotations(root) == 0
    ruff = [sys.executable, "-m", "ruff", "check", "--no-cache", other]
    assert subprocess.run(ruff, cwd=root, check=False).returncode == 0


def test_the_commit_hook_and_the_lint_run_check_the_compiled_modules() -> None:
    """Both run the build script's own check, which reads its list; neither names a module."""
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text())
    hooks = [hook for repo in config["repos"] for hook in repo["hooks"]]
    [hook] = [h for h in hooks if shlex.split(h.get("entry", ""))[1:] == _CHECK]
    assert hook["pass_filenames"] is False
    assert "files" not in hook and "exclude" not in hook and "stages" not in hook
    lint = yaml.safe_load((_ROOT / ".github" / "workflows" / "lint.yml").read_text())
    steps = lint["jobs"]["lint"]["steps"]
    [step] = [s for s in steps if shlex.split(s.get("run", ""))[-2:] == _CHECK]
    assert "if" not in step and "continue-on-error" not in step
