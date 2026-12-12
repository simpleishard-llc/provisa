# Copyright (c) 2026 Kenneth Stott
# Canary: 5ab762aa-4733-4aef-a1b8-de17d29c9583
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The API process's import computes neither the polyfill grid nor the zones' readings (REQ-2403).

Cold start, from process start to the first answered query, counts every second the import of
provisa.api.app spends. The polyfill GRID (every family module imported, every rule parsed) and
pg_zones.NAMES (every pinned zone sampled two years ahead) are built on their first use, not at
import. Each import runs in a fresh interpreter.
"""

# Requirements: REQ-2403, REQ-2236, REQ-2167

import json
import logging
import subprocess
import sys

import pytest

from tests.helpers import RendersTrees


def _probe(statement: str) -> str:
    probe = (
        "import sys\n"
        # Built: held as a module constant, or cached by the builder that takes it on first use.
        "def _built(module, constant, builder):\n"
        "    if constant in vars(module):\n"
        "        return True\n"
        "    return getattr(module, builder).cache_info().currsize > 0\n"
        f"{statement}\n"
        "poly = sys.modules.get('provisa.transpiler.polyfill')\n"
        "zones = sys.modules.get('provisa.transpiler.pg_zones')\n"
        "print('built:'"
        " + ('grid,' if poly is not None and _built(poly, 'GRID', '_grid') else '')"
        " + ('names,' if zones is not None and _built(zones, 'NAMES', '_names') else ''))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=300
    )
    return next(line for line in out.stdout.splitlines() if line.startswith("built:"))


def test_importing_the_api_app_builds_neither_the_grid_nor_the_zone_readings():
    assert _probe("import provisa.api.app") == "built:"


#: Run in a fresh interpreter: the worker's warm-up step for DuckDB, then a statement whose call a
#: grid row writes there, counting the texts sqlglot parses for it and for a later one of its shape.
_WARMED = """
import json
import sqlglot.parser
from provisa.api.app_startup import _warm_translator
from provisa.transpiler import pg_zones, polyfill
from provisa.transpiler.polyfill import notation
from provisa.transpiler.transpile import transpile_to_duckdb

before = notation.replacement.cache_info().currsize
_warm_translator("duckdb")
forms = notation.replacement.cache_info().currsize
parses = [0]
parse = sqlglot.parser.Parser.parse


def counted(self, *args, **kwargs):
    parses[0] += 1
    return parse(self, *args, **kwargs)


sqlglot.parser.Parser.parse = counted


def transpiled(sql):
    parses[0] = 0
    return transpile_to_duckdb(sql, generated=False), parses[0]


written, first = transpiled("SELECT trim_array(ARRAY[1, 2, 3], 1) AS a")
_, later = transpiled("SELECT trim_array(ARRAY[4, 5, 6], 2) AS b")
print(json.dumps({
    "before": before,
    "forms": forms,
    "read_after": notation.replacement.cache_info().currsize - forms,
    "zones": pg_zones._names.cache_info().currsize,
    "written": written,
    "first": first,
    "later": later,
}))
"""


def test_the_warm_up_reads_the_engines_forms_so_the_first_statement_does_not():
    ran = subprocess.run(
        [sys.executable, "-c", _WARMED], capture_output=True, text=True, check=True, timeout=300
    )
    counts = json.loads(ran.stdout.strip().splitlines()[-1])
    assert counts["before"] == 0, "the import parsed the grid's forms"
    assert counts["forms"] > 0 and counts["zones"] == 1
    assert "trim_array" not in counts["written"].lower()  # a grid row wrote it
    assert counts["read_after"] == 0
    assert counts["first"] == counts["later"]


def test_the_grid_is_built_once_on_its_first_read():
    from provisa.transpiler import polyfill
    from provisa.transpiler.polyfill import GRID

    assert polyfill.GRID is GRID
    assert GRID.names_on("duckdb")


def test_the_zone_readings_are_taken_once_on_their_first_read():
    from provisa.transpiler import pg_zones

    first = pg_zones.NAMES
    assert first is pg_zones.NAMES
    assert "'Europe/Dublin'" in first


def test_other_missing_attributes_still_raise():
    from provisa.transpiler import pg_zones, polyfill

    with pytest.raises(AttributeError):
        _ = polyfill.NOT_A_NAME  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(AttributeError):
        _ = pg_zones.NOT_A_NAME  # pyright: ignore[reportAttributeAccessIssue]


def test_the_catalog_answers_name_the_zone_functions_their_macros_answer():
    from provisa.pgwire import catalog_server_answers as answers

    with_zones = answers._answers(zones=True)  # pyright: ignore[reportPrivateUsage]
    without = answers._answers(zones=False)  # pyright: ignore[reportPrivateUsage]
    added = (set(with_zones.scalar) | set(with_zones.table)) - (
        set(without.scalar) | set(without.table)
    )
    assert added == set(answers._ZONE_FUNCTIONS)  # pyright: ignore[reportPrivateUsage]
    assert added <= answers.ANSWERED


@pytest.mark.asyncio
async def test_the_worker_warms_its_engines_dialect_before_its_first_statement(monkeypatch):
    from provisa.api import app_startup
    from provisa.api.admin import schema as admin_schema_mod
    from provisa.api.app import state

    done: list[str] = []

    class _Engine(RendersTrees):
        dialect = "trino"

        def is_connected(self) -> bool:
            return True

        def cache_catalog(self) -> None:
            return None

        async def execute_engine(self, _statement, *, authorization) -> None:
            done.append("statement")

    class _Result:
        errors = None

    async def _execute(_query, context_value):
        return _Result()

    monkeypatch.setattr(state, "federation_engine", _Engine(), raising=False)
    monkeypatch.setattr(state, "is_warm", False, raising=False)
    monkeypatch.setattr(admin_schema_mod.admin_schema, "execute", _execute)
    monkeypatch.setattr(app_startup.gc, "freeze", lambda: None)
    monkeypatch.setattr(app_startup, "_warm_translator", lambda dialect: done.append(dialect))
    await app_startup._warmup_readiness(logging.getLogger("test"))
    assert done == ["trino", "statement"]
    assert state.is_warm
