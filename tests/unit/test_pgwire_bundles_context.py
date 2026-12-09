# Copyright (c) 2026 Kenneth Stott
# Canary: 8e4b2f90-6a1d-4c37-b5e8-0d9a3c7f1b64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""tests.pgwire_bundles.build_context_args: the bundles directory as a build context."""

from tests import pgwire_bundles


def test_set_names_the_directory_as_the_pgwire_bundles_context(monkeypatch):
    monkeypatch.setenv(pgwire_bundles.ENV, "/ci/bundles")
    assert pgwire_bundles.build_context_args() == [
        "--build-context",
        "pgwire-bundles=/ci/bundles",
    ]


def test_unset_adds_no_context(monkeypatch):
    monkeypatch.delenv(pgwire_bundles.ENV, raising=False)
    assert pgwire_bundles.build_context_args() == []
