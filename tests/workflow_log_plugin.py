# Copyright (c) 2026 Kenneth Stott
# Canary: 669f6491-bb5f-4928-ba91-d02a5eb130c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pytest hooks of tests/workflow_log.py: no failing test's report holds a credential."""

from __future__ import annotations

import pytest

from tests import workflow_log


def pytest_configure(config: pytest.Config) -> None:
    workflow_log.write_past_capture(config.pluginmanager.getplugin("capturemanager"))
    workflow_log.quiet_cloud_clients()


# tryfirst makes this the outermost wrapper: it sees the report after every other hook wrote to it.
@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):  # pyright: ignore[reportUnusedParameter]
    outcome = yield
    report = outcome.get_result()
    report.sections = [(name, workflow_log.redact(text)) for name, text in report.sections]
    if isinstance(report.longrepr, tuple):  # a skip: (file, line, reason)
        path, lineno, reason = report.longrepr
        report.longrepr = (path, lineno, workflow_log.redact(reason))
    elif report.longrepr is not None:
        said = str(report.longrepr)
        # Only a report that holds a value is replaced: text has no colour and no crash location.
        if (clean := workflow_log.redact(said)) != said:
            report.longrepr = clean
