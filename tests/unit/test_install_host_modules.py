# Copyright (c) 2026 Kenneth Stott
# Canary: 561f9bd7-504b-4f7d-a070-38af11be3929
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A direct PostgreSQL read imports only what an install brings (REQ-2269, REQ-229). install-host.sh
installs ``provisa[embedded]``: the client library of another source (``oracledb``) is an extra it
does not take, which every development checkout has, so only the declarations tell. Nightly run
51580652291 answered such a read with ModuleNotFoundError."""

# Requirements: REQ-229, REQ-2269, REQ-2404
from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from importlib.metadata import packages_distributions
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

# What answers POST /data/sql and /data/graphql on a direct PostgreSQL source and keeps the read
# for the compiled adapter: each function of these runs on that path.
_PATH = (
    "provisa.api.http_sql",
    "provisa.api.http_graphql",
    "provisa.api.kept_reads",
    "provisa.executor.drivers.postgresql",
)
# In Provisa's own wheel (pyproject.toml, tool.setuptools.packages.find).
_OWN = {"provisa", "buenavista"}


def _file(module: str) -> Path | None:
    base = REPO.joinpath(*module.split("."))
    for file in (base.with_suffix(".py"), base / "__init__.py"):
        if file.is_file():
            return file
    return None


def _type_checking(node: ast.AST) -> bool:
    return isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test)


def _imports(node: ast.AST, *, inside_functions: bool) -> Iterator[ast.Import | ast.ImportFrom]:
    """The imports that run with ``node``'s body, those of its functions when asked for."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            yield child
        elif _type_checking(child):
            for other in child.orelse:  # pyright: ignore[reportAttributeAccessIssue]
                yield from _imports(ast.Module([other], []), inside_functions=inside_functions)
        elif inside_functions or not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield from _imports(child, inside_functions=inside_functions)


def _names(node: ast.Import | ast.ImportFrom, module: str, file: Path) -> list[str]:
    """The modules an import statement may load: ``from a import b`` may load ``a.b``."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    source = node.module or ""
    if node.level:
        package = module.split(".") if file.name == "__init__.py" else module.split(".")[:-1]
        source = ".".join([*package[: len(package) - node.level + 1], *filter(None, [source])])
    return [source, *(f"{source}.{alias.name}" for alias in node.names)]


def _imported() -> dict[str, str]:
    """Each package outside Provisa's wheel the path imports, with the module that imports it."""
    found: dict[str, str] = {}
    seen: set[str] = set()
    waiting = list(_PATH)
    while waiting:
        module = waiting.pop()
        file = _file(module)
        if module in seen or file is None:
            continue
        seen.add(module)
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for node in _imports(tree, inside_functions=module in _PATH):
            for name in _names(node, module, file):
                root = name.partition(".")[0]
                if root == "provisa":
                    parts = name.split(".")
                    waiting.extend(".".join(parts[:n]) for n in range(1, len(parts) + 1))
                elif root not in _OWN and root not in sys.stdlib_module_names:
                    found.setdefault(root, module)
    assert seen >= set(_PATH)
    return found


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _installed_by_install_host() -> set[str]:
    """The distributions ``provisa[embedded]`` brings, by uv.lock: its dependencies, the extra's,
    and theirs."""
    lock = tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))
    packages: dict[str, list[dict]] = {}
    for package in lock["package"]:
        packages.setdefault(package["name"], []).append(package)
    brought: set[tuple[str, str]] = set()
    waiting = [("provisa", ""), ("provisa", "embedded")]
    while waiting:
        name, extra = waiting.pop()
        if (name, extra) in brought:
            continue
        brought.add((name, extra))
        for package in packages[name]:
            needs = (
                package.get("optional-dependencies", {}).get(extra, [])
                if extra
                else package.get("dependencies", [])
            )
            for need in needs:
                waiting.append((need["name"], ""))
                waiting.extend((need["name"], e) for e in need.get("extra", []))
    return {_normal(name) for name, _ in brought}


def test_install_host_installs_provisa_with_the_embedded_extra():
    """The set of packages the next test compares with is the one install-host.sh installs."""
    script = (REPO / "scripts" / "install-host.sh").read_text(encoding="utf-8")
    assert '"${provisa_whl}[embedded]"' in script


def test_a_direct_postgresql_read_imports_only_declared_packages():
    distributions = packages_distributions()
    brought = _installed_by_install_host()
    missing = {
        root: module
        for root, module in _imported().items()
        if not brought & {_normal(d) for d in distributions.get(root, [root])}
    }
    assert missing == {}


_ASKED = """
import sys

class Absent:
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in {"oracledb", "pyodbc", "pymysql"}:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)

sys.meta_path.insert(0, Absent())
from provisa.api.kept_reads import run_by_python
from provisa.executor.drivers.postgresql import PostgreSQLDriver
print(run_by_python(PostgreSQLDriver()))
"""


def test_a_postgresql_driver_is_asked_without_another_sources_client_library():
    """A process of its own: this one may have imported the libraries already."""
    done = subprocess.run(
        [sys.executable, "-c", _ASKED], cwd=REPO, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split()[-1] == "False"


@pytest.mark.parametrize("source_type", ["mysql", "mariadb", "singlestore", "oracle", "sqlserver"])
def test_the_measured_sources_drivers_still_run_a_kept_read(source_type: str):
    """REQ-2404 (amended 2026-12-14): MySQL's, Oracle's and SQL Server's drivers run a kept read's
    statement for the adapter."""
    from provisa.api.kept_reads import run_by_python
    from provisa.executor.drivers.registry import create_driver

    assert run_by_python(create_driver(source_type))
