# Copyright (c) 2026 Kenneth Stott
# Canary: 3694dfc5-3be4-4d1b-9509-d41e04509dc6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeps a credential out of a test run's output.

The workflow logs are public, and so is the junit report a lane uploads. A repository secret is
masked in the log by the runner; a password a fixture makes, or a token it is handed, is not. Three
things keep one out:

- :func:`masked` is called on it where it is made, before anything else sees it. The runner then
  masks it in the log of every later line and step of the job.
- A failing test's report has every such value, and every credential the run was given
  (:func:`tests.env_creds.credential_values`, ``key_file_secrets``), replaced before it is printed or written to the
  junit report, which the runner does not mask.
- The cloud clients log their requests whole at DEBUG, the level pytest captures and prints with a
  failure: botocore writes ``adminUserPassword`` as sent. :func:`quiet_cloud_clients` stops that.

``tests/workflow_log_plugin.py`` is the last two as pytest hooks; ``tests/conftest.py`` registers it.
This module imports no pytest: the scripts that make a cluster outside a test run use it too.
``tests/unit/test_workflow_log.py`` fails when a fixture makes a password and does not mask it.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

#: The loggers of the clients that carry a credential to a cloud, or write the headers that do.
CLOUD_CLIENT_LOGGERS = (
    "boto3",
    "botocore",
    "s3transfer",
    "pyathena",
    "azure",
    "msal",
    "google",
    "googleapiclient",
    "snowflake",
    "databricks",
    "singlestoredb",
    "oauthlib",
    "httpcore",
    "hpack",
)

_REDACTED = "***"
# A short line of a key file ("}", "-----END") is no secret, and replacing it would ruin a report.
_LEAST_LINE = 16

_values: set[str] = set()
_capture: Any = None  # pytest's capture manager, in a pytest process (write_past_capture)


def write_past_capture(capture_manager: Any) -> None:
    """This process is a pytest one, and captures its output with ``capture_manager``."""
    global _capture
    _capture = capture_manager


def hold(value: str) -> None:
    """Keep ``value`` out of this process's test reports: as it is, as a repr or JSON writes it,
    and each line of one that has several (a private key)."""
    if not value:
        raise ValueError("an empty credential: nothing to mask")
    _values.update({value, json.dumps(value)[1:-1]})
    _values.update(line for line in value.splitlines() if len(line) >= _LEAST_LINE)


def masked(value: str) -> str:
    """``value``, a credential this run made or was handed, masked from here on."""
    hold(value)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        data = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        # The newline first: the runner takes a command only at the start of a line. stderr, not
        # stdout: an xdist worker's stdout is closed, and scripts/redshift_e2e.py's is its answer.
        line = f"\n::add-mask::{data}\n".encode()
        if _capture is None:
            os.write(2, line)
        else:
            # Captured, the command would reach the runner with the failure it is to mask, or never.
            with _capture.global_and_fixture_disabled():
                os.write(2, line)
    return value


def redact(text: str) -> str:
    # Longest first: one value may contain another.
    for value in sorted(_values, key=len, reverse=True):
        text = text.replace(value, _REDACTED)
    return text


def quiet_cloud_clients() -> None:
    for name in CLOUD_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
