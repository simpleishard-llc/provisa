# Copyright (c) 2026 Kenneth Stott
# Canary: 21853d8e-f0d7-43de-87a9-c7bf25190191
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: the pages say how a model change reaches production, checked against the setting
they describe."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from provisa.core import settings_registry
from provisa.core.config_watch import INTERVAL_SETTING

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_DEPLOY = "Changing a production model"
_RUNNING = "Changing the model of a running server"


def _section() -> str:
    text = (_DOCS / "environments.md").read_text()
    heading = f"\n## {_DEPLOY}\n"
    assert text.count(heading) == 1
    return re.split(r"^## ", text.split(heading, 1)[1], maxsplit=1, flags=re.M)[0]


def test_production_changes_by_deployment_and_a_restart() -> None:
    practice = _section().split(f"### {_RUNNING}\n", 1)[0]
    steps = re.findall(r"^\d\. (\w+)", practice, flags=re.M)
    assert steps == ["Make", "Promote", "Deploy", "Restart"]
    assert "supported practice for production" in practice


def test_a_running_server_s_change_is_stated_with_the_setting_s_own_default() -> None:
    running = _section().split(f"### {_RUNNING}\n", 1)[1]
    setting = settings_registry.setting(INTERVAL_SETTING)
    assert f"{setting.default:g} seconds by default" in running
    assert setting.config_path is not None
    assert f"`{'.'.join(setting.config_path)}`" in running
    assert "may finish under the model it began with" in running


@pytest.mark.parametrize(
    "page", ["admin.md", "how-to-scale.md", "install-host.md", "access-model.md"]
)
def test_the_pages_that_speak_of_changes_link_the_practice(page: str) -> None:
    anchor = _DEPLOY.lower().replace(" ", "-")
    assert f"(environments.md#{anchor})" in (_DOCS / page).read_text()


def test_grpc_reference_promises_no_more_than_the_interval() -> None:
    text = (_DOCS / "api-reference.md").read_text()
    assert "described by the next call" not in text
    assert f"(environments.md#{_RUNNING.lower().replace(' ', '-')})" in text
