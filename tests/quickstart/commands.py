# Copyright (c) 2026 Kenneth Stott
# Canary: 44129680-7115-4cca-9367-5a44c4a234b2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pip quick start, as every page that gives it must give it.

The clean-install check (test_pip_quickstart.py) runs these lines in a fresh virtual environment;
tests/unit/test_pip_quickstart_docs.py holds every page that gives the quick start to them.
"""

from __future__ import annotations

#: provisa requires Python >=3.12,<3.13 (pyproject.toml requires-python).
VENV = "python3.12 -m venv .venv"
ACTIVATE = "source .venv/bin/activate"
#: The requirement the quick start installs: the bare package, with no extra (REQ-2443). An extra
#: adds capability (``vector``: the library local embedding models run on; ``demo``: the checker
#: the demo's data-quality scan runs); a feature whose extra is missing is refused when used.
REQUIREMENT = "provisa"
INSTALL = f"pip install {REQUIREMENT}"
#: PyPI's Linux torch wheel is the CUDA build; the CPU index keeps its GPU libraries out of an
#: install with the vector extra. The pages name it beside that extra.
TORCH_CPU_INDEX = "https://download.pytorch.org/whl/cpu"
RUN = "provisa run --demo"
#: The first query the quick start gives, answered by the demo.
FIRST_QUERY = "SELECT * FROM pet_store.inquiries LIMIT 5"
