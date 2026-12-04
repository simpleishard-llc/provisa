# Copyright (c) 2026 Kenneth Stott
# Canary: ed2d843d-f316-43f1-98fb-53a32b0b0af4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Importing provisa_client in an IPython kernel registers %%sql, %%graphql, %%cypher and %%sparql, so the
shipped notebook runs in a desktop Jupyter with no %load_ext cell; in plain Python the import
registers nothing and leaves IPython unimported. Each case runs in its own interpreter, so the
import is a fresh one and no other test's shell is in play."""

# Requirements: REQ-2071

import json
import subprocess
import sys
import textwrap
from pathlib import Path

NOTEBOOK = (
    Path(__file__).resolve().parents[2]
    / "provisa-notebook"
    / "provisa_notebook"
    / "notebooks"
    / "Provisa.ipynb"
)


def _run(script: str) -> str:
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_importing_in_an_ipython_shell_registers_the_four_cell_magics():
    out = _run(
        """
        from IPython.core.interactiveshell import InteractiveShell

        ip = InteractiveShell.instance()
        assert not {"sql", "graphql", "cypher", "sparql"} & set(ip.magics_manager.magics["cell"])
        import provisa_client

        print(sorted({"sql", "graphql", "cypher", "sparql"} & set(ip.magics_manager.magics["cell"])))
        print(ip.extension_manager.load_extension("provisa_client"))
        """
    )
    assert out.splitlines() == ["['cypher', 'graphql', 'sparql', 'sql']", "already loaded"]


def test_importing_in_plain_python_registers_nothing_and_leaves_ipython_unimported():
    out = _run(
        """
        import sys

        import provisa_client

        print(sorted(m for m in sys.modules if m == "IPython" or m.startswith("IPython.")))
        print("provisa_client.magics" in sys.modules)
        """
    )
    assert out.splitlines() == ["[]", "False"]


def test_the_shipped_notebook_runs_in_a_plain_ipython_shell_and_then_sql_is_the_magic():
    cells = [
        "".join(c["source"])
        for c in json.loads(NOTEBOOK.read_text())["cells"]
        if c["cell_type"] == "code"
    ]
    assert not any("load_ext" in cell for cell in cells)
    out = _run(
        f"""
        import os

        import httpx
        import pandas as pd
        import respx
        from IPython.core.interactiveshell import InteractiveShell

        os.environ["PROVISA_URL"] = "https://p.example"
        os.environ["PROVISA_TOKEN"] = "provisa_pat_x"
        os.environ["PROVISA_TRANSPORT"] = "http"
        ip = InteractiveShell.instance()
        # %pip installs from the network; here the package is already installed.
        ip.register_magic_function(lambda line: None, "line", "pip")
        with respx.mock:
            respx.get("https://p.example/auth/me").mock(
                return_value=httpx.Response(200, json={{"user_id": "u1"}})
            )
            for cell in {cells!r}:
                result = ip.run_cell(cell)
                result.raise_error()

        from provisa_client import magics

        magics.query = lambda text, *, role=None, variables=None: pd.DataFrame({{"q": [text]}})
        result = ip.run_cell("%%sql orders\\nSELECT 1\\n")
        result.raise_error()
        print(ip.user_ns["orders"]["q"].tolist())
        """
    )
    assert out.splitlines()[-1] == "['SELECT 1\\n']"
