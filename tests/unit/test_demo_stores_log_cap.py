# Copyright (c) 2026 Kenneth Stott
# Canary: c6dcc025-f3d5-4043-bd74-cb113b4baa63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every shared demo store's container log is capped (REQ-2049).

Docker's json-file driver keeps a container's log unbounded by default. On the sandbox VM the
shared Mongo's log reached 2.3 GB (2026-12-05), part of the disk that filled to 92% and jammed
Elasticsearch, which broke the reviews demo."""

# Requirements: REQ-2049

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_COMPOSE = (
    Path(__file__).resolve().parents[2]
    / "packaging"
    / "linux"
    / "demo-stores"
    / "docker-compose.shared.yml"
)


def _services() -> dict[str, dict]:
    return yaml.safe_load(_COMPOSE.read_text())["services"]


def test_there_are_services_to_check():
    assert _services()


@pytest.mark.parametrize("service", sorted(_services()))
def test_each_service_caps_its_log(service):
    logging = _services()[service].get("logging")
    assert logging == {
        "driver": "json-file",
        "options": {"max-size": "100m", "max-file": "3"},
    }, f"{service}: {logging!r}"
