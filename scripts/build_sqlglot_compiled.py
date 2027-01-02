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

``<python>`` is an interpreter of the runtime's version with what ``--requires`` prints installed.
The written ``provisa`` package is a copy of this checkout's, with the compiled modules beside
their sources: rebuild after editing them. pytest puts the checkout ahead of PYTHONPATH, so a test
run needs the build in place: the environment's own Python, given ``--install DIR``, puts
DIR/sqlglot over its sqlglot and Provisa's compiled modules beside the checkout's sources. CI's run
of the unit suite on the build (.github/workflows/compiled-build.yml) does that.

``--key`` prints the digest of what a build is made from, which the build records with the modules
it compiled (MANIFEST): CI keeps a build by it, and ``--install`` refuses a build of other sources.

What the compiled build refuses is held to on the plain one by
tests/unit/test_sqlglot_compiled_rules.py.

A module of PROVISA_COMPILED is fully typed (REQ-2404): the commit hook and CI's lint run check
that list, and no other module, with ruff's annotation rules:

    .venv/bin/python scripts/build_sqlglot_compiled.py --check-annotations
"""

# Requirements: REQ-2242, REQ-2404

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
#: Provisa's modules compiled with sqlglot's, as paths under the build root. The one list of them:
#: the build and the annotation check both read it.
PROVISA_COMPILED = [
    "provisa/pgcatalog_core/dollar_quotes.py",
    "provisa/transpiler/sqlglot_nodes.py",
    "provisa/transpiler/sqlglot_ext.py",
]
#: What the build runs with, beside the sqlglot version uv.lock holds.
BUILD_REQUIRES = ["mypy==2.4.1", "setuptools==84.2.1", "types-python-dateutil==2.9.0.20261122"]
#: The build's record of itself, at its root: its ``key`` and the dotted ``modules`` it compiled.
MANIFEST = "compiled-build.json"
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
#: What and_, or_ and xor declare and cast their answer to, and how often sqlglot says each. One
#: operand alone is answered as it is, and need not be a Condition (a Subquery is none).
_CONNECTED = {
    ") -> Condition:": (") -> Expr:", 7),
    "t.cast(Condition, _combine(": ("t.cast(Expr, _combine(", 3),
}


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


def _connectors_answer_any_node(sqlglot_dir: Path) -> None:
    """Declare that ``and_``, ``or_`` and ``xor`` answer an ``Expr`` (:data:`_CONNECTED`): a
    builder's ``where`` is written with ``and_``."""
    path = sqlglot_dir / "expressions" / "core.py"
    text = path.read_text()
    for declared, (answered, times) in _CONNECTED.items():
        if text.count(declared) != times:
            raise SystemExit(f"{path}: and_, or_ and xor are not declared as this script expects")
        text = text.replace(declared, answered)
    path.write_text(text)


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


#: The build's mypy settings. mypyc reads every Provisa module the compiled ones import, directly or
#: not, for its types only (REQ-2404), so what mypy finds in one is not the build's to refuse:
#: ``follow_imports = silent`` says so of a source, and of a stub only with this setting, which has
#: no command-line flag. protoc writes a stub mypy refuses (FlightSql_pb2.pyi: a module's ClassVar).
_MYPY_SETTINGS = """[mypy]
follow_imports = silent
follow_imports_for_stubs = True
ignore_missing_imports = True
"""


def _write_setup(out: Path, sources: list[str]) -> None:
    """The ``setup.py`` of ``out`` that compiles ``sources``, and the mypy settings it names."""
    (out / "mypy.ini").write_text(_MYPY_SETTINGS)
    (out / "setup.py").write_text(_SETUP.format(paths=[*sources, "--config-file=mypy.ini"]))


def _locked_sqlglot() -> str:
    packages = tomllib.loads((REPO / "uv.lock").read_text())["package"]
    [version] = [p["version"] for p in packages if p["name"] == "sqlglot"]
    return version


def requires() -> list[str]:
    """The packages the build's interpreter has installed."""
    return [*BUILD_REQUIRES, f"sqlglot=={_locked_sqlglot()}"]


def _files_named(root: Path, dotted: str) -> list[Path]:
    """The files of ``root`` importing ``dotted`` reads: the module, the packages above it, and the
    module holding it where ``dotted`` names something in one (``from module import name``)."""
    parts = dotted.split(".")
    paths = [root.joinpath(*parts[:end]) for end in range(1, len(parts) + 1)]
    named = [f for path in paths for f in (path / "__init__.py", path.with_suffix(".py"))]
    return [f for f in named if f.is_file()]


def _read_for_types(root: Path) -> list[Path]:
    """PROVISA_COMPILED's files and every Provisa module they import, directly or not: what mypyc
    reads of the checkout ``root``, as the types of an import decide the code compiled from it."""
    waiting = [root / path for path in PROVISA_COMPILED]
    read: set[Path] = set()
    while waiting:
        path = waiting.pop()
        if path in read:
            continue
        read.add(path)
        package = ".".join(path.relative_to(root).parent.parts)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                named = "." * node.level + (node.module or "")
                base = importlib.util.resolve_name(named, package)
                names = [f"{base}.{alias.name}" for alias in node.names]
            else:
                continue
            for name in names:
                if name.split(".")[0] == "provisa":
                    waiting += _files_named(root, name)
    return sorted(read)


def key(root: Path) -> str:
    """The digest of what the build of the checkout ``root`` is made from: this script, the
    packages it runs with and the Provisa modules mypyc reads."""
    digest = hashlib.sha256("\n".join(requires()).encode())
    read = {str(path.relative_to(root)): path for path in _read_for_types(root)}
    for name, path in {"the build script": Path(__file__), **read}.items():
        content = path.read_bytes()
        digest.update(f"\n{name} {len(content)}\n".encode())
        digest.update(content)
    return digest.hexdigest()


def _dotted(source: str) -> str:
    return source.removesuffix(".py").replace("/", ".")


def install(built: Path, root: Path, sqlglot_dir: Path) -> None:
    """Put ``built`` in place: its sqlglot over ``sqlglot_dir``, and Provisa's compiled modules
    beside their sources in the checkout ``root``."""
    made_from = json.loads((built / MANIFEST).read_text())["key"]
    if made_from != key(root):
        raise SystemExit(f"{built} was not built from this checkout's sources: build it again")
    files = {f: sqlglot_dir / f.relative_to(built / "sqlglot") for f in built.glob("sqlglot/**/*")}
    for source in PROVISA_COMPILED:
        stem = built / source.removesuffix(".py")
        binaries = [*stem.parent.glob(f"{stem.name}.*"), *stem.parent.glob(f"{stem.name}__mypyc.*")]
        files |= {f: root / f.relative_to(built) for f in binaries if f.suffix in (".so", ".pyd")}
    for source, target in files.items():
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            # uv links an environment's files to its cache's: a new file leaves the cache's as it is.
            target.unlink(missing_ok=True)
            shutil.copy(source, target)


def build(out: Path) -> None:
    version = importlib.metadata.version("sqlglot")
    if version != _locked_sqlglot():
        raise SystemExit(f"sqlglot {version} is installed; uv.lock has {_locked_sqlglot()}")
    made_from = key(REPO)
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
    _connectors_answer_any_node(out / "sqlglot")
    shutil.copytree(
        REPO / "provisa",
        out / "provisa",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    sources = [f"sqlglot/{s}" for s in _sqlglotc_sources(sqlglotc_src, out / "sqlglot")]
    _write_setup(out, [*sources, *PROVISA_COMPILED])
    subprocess.run(
        [sys.executable, "setup.py", "build_ext", "--inplace", "-j", str(os.cpu_count() or 1)],
        cwd=out,
        check=True,
    )
    shutil.rmtree(out / "build")
    (out / "setup.py").unlink()
    (out / "mypy.ini").unlink()
    shutil.rmtree(work)
    modules = [_dotted(source) for source in [*sources, *PROVISA_COMPILED]]
    (out / MANIFEST).write_text(json.dumps({"key": made_from, "modules": modules}, indent=1) + "\n")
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
    action.add_argument(
        "--requires", action="store_true", help="print the packages the build runs with"
    )
    action.add_argument(
        "--key", action="store_true", help="print the digest of what a build is made from"
    )
    action.add_argument(
        "--install", type=Path, help="put the build of this directory in place here"
    )
    args = parser.parse_args()
    if args.check_annotations:
        sys.exit(check_annotations(REPO))
    if args.requires:
        print("\n".join(requires()))
    elif args.key:
        print(key(REPO))
    elif args.install:
        sqlglot_spec = importlib.util.find_spec("sqlglot")
        if sqlglot_spec is None or sqlglot_spec.origin is None:
            raise SystemExit("--install: this Python has no sqlglot to put the build over")
        install(args.install.resolve(), REPO, Path(sqlglot_spec.origin).parent)
    else:
        build(args.out.resolve())


if __name__ == "__main__":
    main()
