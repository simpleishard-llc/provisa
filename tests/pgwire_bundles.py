# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c6a1e-3b7f-4e52-9a48-7c1f2b9e6d30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pgwire bundles directory, as an image build is given it (REQ-294, REQ-1989).

Dockerfile and Dockerfile.dev stage every pgwire bundle at build time and fetch each from Maven
unless the build's ``pgwire-bundles`` context holds it. In CI .github/actions/pgwire-bundles primes
the directory once per pin and sets PROVISA_PGWIRE_BUNDLES; a test that builds an image gives the
build that directory. Unset, the build is a plain one that fetches (a local run without prebuilt
bundles: the design, not a fallback).
"""

from __future__ import annotations

import os

ENV = "PROVISA_PGWIRE_BUNDLES"
#: The Dockerfiles' stage the directory takes the place of.
STAGE = "pgwire-bundles"


def build_context_args() -> list[str]:
    """``docker build`` arguments that put the bundles directory in the Dockerfile's
    ``pgwire-bundles`` stage's place; empty when the environment does not name a directory."""
    if ENV not in os.environ:
        return []
    directory = os.environ[ENV]
    print(f"docker build: {STAGE} context {directory} ({ENV})")
    return ["--build-context", f"{STAGE}={directory}"]
