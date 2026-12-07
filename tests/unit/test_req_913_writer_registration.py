# Copyright (c) 2026 Kenneth Stott
# Canary: 285a78ac-1c75-4680-986a-614fdfe8ff09
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a writer node registered by a module imported after its dialect has already written a
statement is still written. SQLGlot builds a generator class's dispatch once, the first time it
writes, so each case runs in a fresh interpreter that writes in the dialect first and only then
imports the module that registers the writer (the server's startup order that refused
``LoadExtension``)."""

# Requirements: REQ-913

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]

_CASES = {
    "duckdb_load_extension": (
        "duckdb",
        "from provisa.federation.duckdb_extensions import load_statement\n"
        "print(load_statement('inet'))",
        "LOAD inet",
    ),
    "trino_routines_head": (
        "trino",
        "from provisa.transpiler.pg_forms_geometric import RoutinesHead\n"
        "print(RoutinesHead(this=exp.select('1')).sql('trino'))",
        "SELECT 1",
    ),
    "hive_show": (
        "hive",
        "from provisa.transpiler import catalog_writers  # noqa: F401\n"
        "print(exp.Show(this='TABLES', db=exp.to_identifier('s')).sql('hive'))",
        "SHOW TABLES IN s",
    ),
    "snowflake_object_operation": (
        "snowflake",
        "from provisa.transpiler.catalog_writers import ObjectOperation\n"
        "node = ObjectOperation(this=exp.to_table('t'), verb=exp.Literal.string('suspend_task'))\n"
        "print(node.sql('snowflake'))",
        "ALTER TASK t SUSPEND",
    ),
}


@pytest.mark.parametrize("case", sorted(_CASES))
def test_writer_registered_after_first_write_is_written(case: str) -> None:
    dialect, body, expected = _CASES[case]
    program = (
        "import sqlglot.expressions as exp\n"
        f"exp.select('1').sql({dialect!r})\n"  # builds the dialect's dispatch first
        f"{body}\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", program], cwd=_ROOT, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert expected in done.stdout.strip()
