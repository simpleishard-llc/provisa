# Copyright (c) 2026 Kenneth Stott
# Canary: 4b534b6d-05c5-4dcc-b9fb-064d4d1a0ace
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: stage the spaCy model the statistical entity types run on, as the other runtime
assets are staged (``provisa.runtime_deps.stage_assets``), once, at install or first launch.

  python -m provisa.entities.text.stage_model

spaCy is an optional install (``provisa[nlp]``): where it is not installed there is no model to
stage and the step stands done (REQ-2282: "spaCy and its models are an optional install"). Where it
is, pip installs the model from the package index it is configured for (PyPI by default;
``pip.conf`` or ``PIP_INDEX_URL`` for an enterprise proxy of it), as the DuckDB extensions are
staged: spaCy's own download command fetches from GitHub release assets, which such proxies
usually refuse (maintainer 2026-12-01). The model is the upstream wheel republished unchanged on
PyPI under a Provisa name (``packaging/spacy-model/repack.py``), importable as ``en_core_web_sm``.
A model already installed, as a devops step installs it for an air-gapped site, is used without
fetching anything. Exit code is non-zero, naming the fix, unless the model is staged afterwards.
"""

# Requirements: REQ-2282

from __future__ import annotations

import importlib.util
import subprocess
import sys

#: The English pipeline whose ``ner`` component detects the standard entity types.
MODEL_NAME = "en_core_web_sm"
#: The model release, compatible with the spaCy 3.8 series the ``nlp`` extra installs.
MODEL_VERSION = "3.8.0"
#: The PyPI distribution that carries the model (the upstream wheel, renamed).
DISTRIBUTION = "provisa-spacy-en-core-web-sm"
REQUIREMENT = f"{DISTRIBUTION}=={MODEL_VERSION}"


def spacy_installed() -> bool:
    return importlib.util.find_spec("spacy") is not None


def model_staged() -> bool:
    return importlib.util.find_spec(MODEL_NAME) is not None


def main(argv: list[str]) -> int:
    if argv:
        print(__doc__)
        return 2
    if not spacy_installed():
        print("spaCy is not installed (an optional install, provisa[nlp]): no model to stage")
        return 0
    if model_staged():
        print(f"spaCy model {MODEL_NAME} is staged")
        return 0
    command = [sys.executable, "-m", "pip", "install", "--no-deps", "--only-binary=:all:"]
    subprocess.run([*command, REQUIREMENT], check=False)
    importlib.invalidate_caches()
    if model_staged():
        print(f"spaCy model {MODEL_NAME} staged")
        return 0
    print(
        f"spaCy model {MODEL_NAME} could not be staged: pip could not install {REQUIREMENT}. "
        "Check the package index pip is configured for, or install that wheel by hand",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
