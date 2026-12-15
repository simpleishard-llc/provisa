# Copyright (c) 2026 SimpleIsHard LLC
# Canary: b6926188-00b8-4651-b7fc-1cb49a57b82c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The site deploy finishes even while main keeps moving.

Main takes commits more often than one site deploy takes, so a deploy that a newer push cancels
never reaches provisa.dev: a fix to the site's forms stayed unpublished for a whole evening. A
running deploy is let finish; GitHub keeps only the newest waiting one, which then publishes main
as it is by then.
"""

from pathlib import Path

import yaml

_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "docs.yml"


def test_a_newer_push_never_cancels_a_running_site_deploy() -> None:
    concurrency = yaml.safe_load(_WORKFLOW.read_text())["concurrency"]
    assert concurrency["group"] == "deploy-site"
    assert concurrency["cancel-in-progress"] is False
