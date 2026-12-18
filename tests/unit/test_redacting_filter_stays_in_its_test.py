# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8f2fb3a7-6e91-4444-ac6b-f21f6ac27dc7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The redacting log filter a test installs does not reach the tests after it (REQ-2087).

``install_on_every_handler`` puts the filter on every handler that exists when it runs, among
them the ``provisa`` logger's server-log handler, which lives as long as the process. That
filter rewrites a record's message in place, so a later test's ``caplog`` saw redacted text or
not depending on which tests ran before it. The two tests below run in file order: the first
installs the filter, the second finds no handler still carrying it.
"""

from __future__ import annotations

import logging

from provisa.core.server_log import send_module_logs_to_server_log
from provisa.observability.redaction_otel import RedactingFilter, install_on_every_handler


def _handlers_with_the_filter() -> list[str]:
    loggers = [logging.getLogger(), *logging.Logger.manager.loggerDict.values()]
    found = [
        f"{getattr(logger, 'name', '?')}: {type(handler).__name__}"
        for logger in loggers
        for handler in getattr(logger, "handlers", ()) or ()
        if any(isinstance(f, RedactingFilter) for f in handler.filters)
    ]
    last = logging.lastResort
    if last is not None and any(isinstance(f, RedactingFilter) for f in last.filters):
        found.append("logging.lastResort")
    return found


def test_a_test_installs_the_filter_on_the_process_wide_handlers():
    send_module_logs_to_server_log()  # the handler a boot attaches once per process
    install_on_every_handler()
    assert any(
        name.startswith("provisa: _ServerLogHandler") for name in _handlers_with_the_filter()
    )


def test_the_next_test_finds_no_handler_carrying_it():
    assert _handlers_with_the_filter() == []
