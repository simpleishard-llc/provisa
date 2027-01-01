# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e70ea8ab-d7b1-46cd-94ab-7ef38fff3def
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How the product starts several workers, read from the compose file that ships."""

# Requirements: REQ-1900

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).parents[1]
HEALTHCHECK = "--timeout-worker-healthcheck"


def worker_healthcheck_s() -> int:
    """How long uvicorn's supervisor waits on a worker's answer in ``docker-compose.app.yml``."""
    compose = yaml.safe_load((REPO / "docker-compose.app.yml").read_text())
    command = compose["services"]["provisa"]["command"]
    return int(command[command.index(HEALTHCHECK) + 1])
