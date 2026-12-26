# Copyright (c) 2026 Kenneth Stott
# Canary: 5b2e8c47-1d93-4a6f-b0e5-7c3a9d2f6e18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Temporary probe (removed in the next commit): times the 40-deep computed literal on main,
the branch tip before the parser fix, and with it, each in fresh processes, in one CI job."""

# Requirements: REQ-345

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

MAIN = "35efb74ce9eaf22f9de980b0c1bba36d23d515a8"
TIP = "4fe1bc0a35c226b237428129698e63954fc288d9"
CHANGED = [
    "provisa/core/cypher_refusal.py",
    "provisa/core/pg_error.py",
    "provisa/security/source_errors.py",
    "provisa/cypher/expr_parser.py",
]

BODY = r"""
import time
t0 = time.perf_counter()
import duckdb, sqlglot
import provisa
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
_EMPTY = CypherLabelMap(nodes={}, relationships={})
t1 = time.perf_counter()
query = "WITH 7 AS x, null AS z RETURN " + "[" * 40 + "x, 'a', z, {k: x}" + "]" * 40 + " AS l"
started = time.perf_counter()
stmt = parse_cypher(query)
parsed = time.perf_counter()
sql_ast, _, graph_vars = cypher_to_sql(stmt, _EMPTY, {})
sql = sqlglot.transpile(sql_ast.sql(dialect="postgres"), read="postgres", write="duckdb")[0]
duckdb.sql(sql).fetchall()
done = time.perf_counter()
print(f"import={t1-t0:.2f} parse={parsed-started:.2f} timed={done-started:.2f} file={provisa.__file__}")
"""


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def _overlay(root: Path, sha: str, files: list[str]) -> Path:
    shutil.copytree("provisa", root / "provisa", symlinks=True)
    for f in files:
        text = _git("show", f"{sha}:{f}")
        (root / f).write_text(text)
    if sha == MAIN:
        (root / "provisa/security/raised_sentences.py").unlink()
    return root


def test_probe_nested_literal_timing():
    _git("fetch", "-q", "--depth=1", "origin", MAIN, TIP)
    base = Path(tempfile.mkdtemp())
    arms = {
        "main": _overlay(base / "main", MAIN, CHANGED),
        "tip": _overlay(base / "tip", TIP, CHANGED),
        "fix": Path.cwd(),
    }
    lines = [f"cpus={os.cpu_count()}"]
    for round_ in range(5):
        for name, root in arms.items():
            env = {**os.environ, "PYTHONPATH": str(root)}
            out = subprocess.run(
                [sys.executable, "-c", BODY],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
            )
            lines.append(f"r{round_} {name}: {out.stdout.strip()} {out.stderr.strip()[-300:]}")
    pytest.fail("\n".join(lines))
