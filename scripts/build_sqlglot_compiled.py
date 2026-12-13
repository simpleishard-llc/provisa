# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7328dce2-3911-414f-b26d-8e56a6a1df1d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Build sqlglot's compiled modules with Provisa's parsers compiled in (REQ-2242).

sqlglot's compiled build (sqlglot[c], mypyc) refuses an interpreted subclass of a compiled class
and ignores a method assigned to one. Provisa's parsers (provisa/transpiler/sqlglot_ext.py) are
therefore compiled in the same mypyc build as sqlglot's modules, as compiled subclasses of its
compiled parsers. Provisa's generators stay interpreted (it makes generator subclasses at run time:
bind_style, federation.sql_nodes), so sqlglot's generator classes are built allowing interpreted
subclasses (``@mypyc_attr(allow_interpreted_subclasses=True)``); its parsers are built as sqlglot
builds them.

The build reads sqlglot's and sqlglotc's source distributions of the installed sqlglot version from
PyPI, compiles sqlglotc's own module list plus PROVISA_COMPILED (the parsers of sqlglot_ext and the
expression classes of sqlglot_nodes) in one mypyc invocation, and writes a directory whose
``sqlglot`` and ``provisa`` packages take precedence when it leads PYTHONPATH:

    <python> scripts/build_sqlglot_compiled.py --out DIR
    PYTHONPATH=DIR .venv/bin/python scripts/bench_compile.py run --label compiled --out x.json

``<python>`` is an interpreter of the runtime's version with mypy (the version sqlglotc's build
requires), setuptools and the same sqlglot installed. The written ``provisa`` package is a copy of
this checkout's, with the compiled modules beside their sources: rebuild after editing them.
pytest puts the checkout ahead of PYTHONPATH, so a test run on the build needs DIR/sqlglot copied
over the environment's and DIR/provisa/transpiler/*.so copied beside the checkout's sources.

What the compiled build refuses is held to on the plain one by
tests/unit/test_sqlglot_compiled_rules.py.

A module of PROVISA_COMPILED is fully typed (REQ-2404): the commit hook and CI's lint run check
that list, and no other module, with ruff's annotation rules:

    .venv/bin/python scripts/build_sqlglot_compiled.py --check-annotations
"""

# Requirements: REQ-2242, REQ-2404

from __future__ import annotations

import argparse
import importlib.metadata
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
#: Provisa's modules compiled with sqlglot's, as paths under the build root. The one list of them:
#: the build and the annotation check both read it.
PROVISA_COMPILED = ["provisa/transpiler/sqlglot_nodes.py", "provisa/transpiler/sqlglot_ext.py"]
_GENERATOR_CLASS = re.compile(r"^(class \w*Generator\b[^\n]*:)$", re.MULTILINE)
_DECORATOR = "@mypyc_attr(allow_interpreted_subclasses=True)\n"
_IMPORT = (
    "from typing import ClassVar as _ClassVar  # Provisa build: generators allow subclasses\n"
    "from sqlglot.helper import mypyc_attr\n"
)
#: A generator's setting (``LIMIT_FETCH = "ALL"``), its type when it states one.
_SETTING = re.compile(r"^    ([A-Z][A-Z0-9_]+)(?:: (?!t\.ClassVar)([^=\n]+?))? = ", re.MULTILINE)
#: exp.func's declared answer. It answers what a dialect's builder makes, which need not be a Func
#: (PostgreSQL's mod is the operator's node); the plain build does not check it and mypyc does.
_FUNC = "def func(\n    name: str, *args: t.Any, copy: bool = True, dialect: DialectType = None, **kwargs: t.Any\n) -> "


def _sdist(package: str, version: str, into: Path) -> Path:
    """``package``'s source distribution of ``version``, unpacked under ``into``."""
    with urllib.request.urlopen(f"https://pypi.org/pypi/{package}/{version}/json") as reply:
        urls = [u["url"] for u in json.load(reply)["urls"] if u["packagetype"] == "sdist"]
    if len(urls) != 1:
        raise SystemExit(f"{package} {version}: expected one sdist on PyPI, found {len(urls)}")
    with urllib.request.urlopen(urls[0]) as reply:
        archive = tarfile.open(fileobj=io.BytesIO(reply.read()), mode="r:gz")
    archive.extractall(into, filter="data")
    return into / f"{package}-{version}"


def _class_setting(setting: re.Match[str]) -> str:
    name, kind = setting.groups()
    return f"    {name}: _ClassVar{f'[{kind}]' if kind else ''} = "


def _func_answers_any_node(sqlglot_dir: Path) -> None:
    """Declare that ``exp.func`` answers an ``Expr`` (:data:`_FUNC`)."""
    path = sqlglot_dir / "expressions" / "builders.py"
    text = path.read_text()
    if text.count(_FUNC + "Func:") != 1:
        raise SystemExit(f"{path}: exp.func is not declared as this script expects")
    path.write_text(text.replace(_FUNC + "Func:", _FUNC + "Expr:"))


def _generators_allow_subclasses(sqlglot_dir: Path) -> int:
    """Mark each generator class of ``sqlglot_dir`` as allowing interpreted subclasses, and its
    settings as the class's: mypyc keeps any other in the instance, where compiled code reads
    sqlglot's value and an interpreted subclass's is ignored without a word (Db2's and SAP HANA's
    ``LIMIT_FETCH``)."""
    marked = 0
    for path in [sqlglot_dir / "generator.py", *sorted((sqlglot_dir / "generators").glob("*.py"))]:
        text = path.read_text()
        text, count = _GENERATOR_CLASS.subn(_DECORATOR + r"\1", text)
        if not count:
            continue
        future = "from __future__ import annotations\n"
        if future not in text:
            raise SystemExit(f"{path}: no __future__ import to place the decorator import after")
        head, first, classes = text.partition(_DECORATOR)
        classes = _SETTING.sub(_class_setting, classes)
        path.write_text((head + first + classes).replace(future, future + "\n" + _IMPORT, 1))
        marked += count
    return marked


def _sqlglotc_sources(sqlglotc_dir: Path, sqlglot_dir: Path) -> list[str]:
    """sqlglotc's own list of compiled modules, relative to ``sqlglot_dir``, read from its setup."""
    setup = (sqlglotc_dir / "setup.py").read_text()
    namespace: dict[str, object] = {"os": os}
    start = setup.index("def _subpkg_files")
    end = setup.index("SRC_DIR = _find_sqlglot_dir()")
    exec(compile(setup[start:end], str(sqlglotc_dir / "setup.py"), "exec"), namespace)  # noqa: S102 -- sqlglotc's own pinned source, read for its module list
    sources = namespace["_source_files"](str(sqlglot_dir))  # type: ignore[operator]
    return [str(source) for source in sources]


_SETUP = """
import os, sys
from setuptools import setup
from mypyc.build import mypycify

os.environ["MYPYPATH"] = os.path.dirname(os.path.abspath(__file__))
setup(
    name="provisa-sqlglot-compiled",
    packages=[],
    ext_modules=mypycify(
        {paths!r},
        opt_level="2",
        debug_level="0",
        separate=True,
        verbose=False,
    ),
)
"""


def build(out: Path) -> None:
    version = importlib.metadata.version("sqlglot")
    if out.exists():
        shutil.rmtree(out)
    work = out.parent / f"{out.name}.work"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    sqlglot_src = _sdist("sqlglot", version, work) / "sqlglot"
    sqlglotc_src = _sdist("sqlglotc", version, work)
    out.mkdir(parents=True)
    shutil.copytree(sqlglot_src, out / "sqlglot")
    marked = _generators_allow_subclasses(out / "sqlglot")
    _func_answers_any_node(out / "sqlglot")
    shutil.copytree(
        REPO / "provisa",
        out / "provisa",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    sources = [f"sqlglot/{s}" for s in _sqlglotc_sources(sqlglotc_src, out / "sqlglot")]
    paths = [
        *sources,
        *PROVISA_COMPILED,
        # Provisa's modules the compiled ones import are read for their types only.
        "--follow-imports=silent",
        "--ignore-missing-imports",
    ]
    (out / "setup.py").write_text(_SETUP.format(paths=paths))
    subprocess.run(
        [sys.executable, "setup.py", "build_ext", "--inplace", "-j", str(os.cpu_count() or 1)],
        cwd=out,
        check=True,
    )
    shutil.rmtree(out / "build")
    (out / "setup.py").unlink()
    shutil.rmtree(work)
    print(
        f"sqlglot {version}: {len(sources)} sqlglot modules and {len(PROVISA_COMPILED)} Provisa "
        f"module(s) compiled, {marked} generator classes allowing subclasses -> {out}"
    )


def check_annotations(root: Path) -> int:
    """ruff's annotation rules (ANN401, which forbids Any, included) over the compiled modules of
    the checkout ``root``: its exit status. A ``noqa`` excuses nothing here."""
    rules = ["--select", "ANN", "--ignore-noqa", "--no-fix", "--no-cache"]
    command = [sys.executable, "-m", "ruff", "check", *rules, *PROVISA_COMPILED]
    return subprocess.run(command, cwd=root, check=False).returncode


def main() -> None:
    parser = argparse.ArgumentParser(description="Build sqlglot compiled with Provisa's parsers.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path, help="directory to write")
    action.add_argument(
        "--check-annotations",
        action="store_true",
        help="build nothing: check that the compiled modules are fully typed",
    )
    args = parser.parse_args()
    if args.check_annotations:
        sys.exit(check_annotations(REPO))
    build(args.out.resolve())


if __name__ == "__main__":
    main()
