# Copyright (c) 2026 Kenneth Stott
# Canary: c4eba16f-cf3a-4fed-a094-05d04064c2e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-469: the SQL catalog is prepared in one place, and transports consume it.

PostgreSQL's catalog (pg_catalog and information_schema, as pgwire serves it to DBeaver and every
other SQL client) is built by Provisa's catalog modules: ``provisa/pgwire/catalog*.py`` over the
catalog core ``provisa/pgcatalog_core``. The pgwire session hands a client's catalog statement to
``provisa.pgwire.catalog`` (``classify`` then ``answer``), Flight SQL's catalog commands read the
same modules, and no transport names a catalog relation or reads the catalog core itself.

The Cypher and GraphQL catalogs are REQ-2312's.
"""

# Requirements: REQ-469

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2] / "provisa"

#: Every client-protocol transport package other than pgwire itself.
TRANSPORTS = (
    "api/airport",
    "api/flight",
    "api/jsonapi",
    "api/mcp",
    "api/odata",
    "api/rest",
    "bolt",
    "graphql_front",
    "grpc",
    "sparql",
    "sparql_query",
)

#: Relations only the catalog modules define: naming one in a transport is building catalog there.
_CATALOG_RELATION = re.compile(r"\bpg_(?:class|namespace|attribute|attrdef|proc|type|index)\b")


def _imports(path: Path) -> set[str]:
    """Every module a file imports from, at any depth (function-level imports included)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def _imported_names(path: Path, module: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names.update(alias.name for alias in node.names)
    return names


def _transport_files() -> list[Path]:
    files = [f for pkg in TRANSPORTS for f in sorted((_ROOT / pkg).rglob("*.py"))]
    assert files, "no transport sources found"
    return files


def test_every_named_transport_package_exists():
    missing = [pkg for pkg in TRANSPORTS if not (_ROOT / pkg).is_dir()]
    assert not missing, f"transport packages moved or renamed: {missing}"


def test_the_pgwire_session_answers_catalog_statements_through_the_catalog_module():
    names = _imported_names(_ROOT / "pgwire" / "server.py", "provisa.pgwire.catalog")
    assert {"classify", "answer"} <= names, names


def test_flight_sql_reads_the_catalog_from_the_catalog_modules():
    modules = _imports(_ROOT / "api" / "flight" / "flightsql_catalog.py")
    catalog = {m for m in modules if m.startswith("provisa.pgwire.catalog")}
    assert catalog, sorted(modules)


@pytest.mark.parametrize("path", _transport_files(), ids=lambda p: str(p.relative_to(_ROOT)))
def test_no_transport_reads_the_catalog_core_itself(path: Path):
    core = sorted(m for m in _imports(path) if m.startswith("provisa.pgcatalog_core"))
    assert not core, f"{path.relative_to(_ROOT)} builds catalog from the core: {core}"


@pytest.mark.parametrize("path", _transport_files(), ids=lambda p: str(p.relative_to(_ROOT)))
def test_no_transport_names_a_catalog_relation(path: Path):
    named = sorted(set(_CATALOG_RELATION.findall(path.read_text())))
    assert not named, f"{path.relative_to(_ROOT)} names catalog relations: {named}"
