# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 4527f472-ff3e-436f-b697-1ddeb2b9b315
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""start-ui-install.sh waits on a named demo's seeder with `docker compose wait`, never an attached `up`.

`docker compose up -d --build` already starts the seeder; a seeder that finishes in under a second
(realcustomers) has exited before a following attached `docker compose up seeder` attaches, and that
attach then sits at "Attaching to seeder-1" forever. `docker compose wait seeder` returns the
service's exit code whether it is still running or already exited. The script is read, never run.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START = (ROOT / "start-ui-install.sh").read_text()

_COMPOSE = r'docker compose -f "\$_NAMED_DIR/docker-compose\.yml"'


def test_no_attached_up_seeder() -> None:
    assert not re.search(rf"{_COMPOSE} up seeder\b", START)


def test_seeder_waited_with_compose_wait() -> None:
    assert re.search(rf"if ! {_COMPOSE} wait seeder; then", START)


def test_failed_seeder_prints_its_logs_and_stops_the_start() -> None:
    block = START.split("wait seeder; then", 1)[1].split("fi", 1)[0]
    assert re.search(rf"{_COMPOSE} logs seeder", block)
    assert "$DEMO_NAME" in block
    assert "exit 1" in block
