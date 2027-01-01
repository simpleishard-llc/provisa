# Copyright (c) 2026 Kenneth Stott
# Canary: 5d3b0a64-7b0e-4c58-9f1c-2e8a6cf4d917
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The registered commands of tests/unit/test_http_sql_cached_reads.py's and
tests/unit/test_pgwire_kept_plan_callers.py's servers (REQ-885)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def badges(_payload: dict[str, Any], _session: Any) -> list[dict[str, Any]]:
    """Every caller's rows: whose each is, its ``owner`` says."""
    return [
        {"id": 1, "owner": "alice"},
        {"id": 2, "owner": "bob"},
        {"id": 3, "owner": "alice"},
    ]


def echoed(payload: dict[str, Any], _session: Any) -> list[dict[str, Any]]:
    """The rows of its relation argument."""
    return payload["given"]["rows"]


def listed(_payload: dict[str, Any], _session: Any) -> list[dict[str, Any]]:
    """The rows the file ``KEPT_READS_LISTED`` names holds as it is called: a test changes them."""
    return json.loads(Path(os.environ["KEPT_READS_LISTED"]).read_text())
