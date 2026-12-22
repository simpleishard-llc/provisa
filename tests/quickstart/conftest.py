# Copyright (c) 2026 Kenneth Stott
# Canary: 3cda6974-3c0e-41ae-8f8a-10e5b41ab0e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The clean-install check runs only when it is named, and a skip in it is a failure.

Each case builds a fresh virtual environment and pip-installs Provisa with the embedding library
(about 700 MB), so a sweep of ``tests/`` (scripts/test-all) must not pick it up: it runs in its own
workflow (.github/workflows/pip-quickstart.yml) or when a run names this directory or a file in it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent


def _names_this_directory(config: pytest.Config) -> bool:
    for arg in config.args:
        path = Path(arg.split("::", 1)[0])
        if not path.is_absolute():
            path = Path(config.invocation_params.dir) / path
        if path.resolve().is_relative_to(_HERE):
            return True
    return False


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _names_this_directory(config):
        return
    mine = [item for item in items if Path(str(item.path)).resolve().is_relative_to(_HERE)]
    if mine:
        config.hook.pytest_deselected(items=mine)
        items[:] = [item for item in items if item not in mine]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.skipped:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        report.outcome = "failed"
        report.longrepr = f"clean-install check did not run: {reason}"
