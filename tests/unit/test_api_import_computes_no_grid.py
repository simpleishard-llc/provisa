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

import subprocess
import sys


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
    import pytest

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
