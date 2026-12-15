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
