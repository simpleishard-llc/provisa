# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2e9a41-5b8d-4f36-a0e1-d94b3c6f2e87
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Users page reads a person's git host username beside their account (``GitIdField`` in
``LocalUsersTab``), so that read asks what the page's other reads ask: user_management in the
environment serving the request (REQ-1539, REQ-1551).

The deployment is ``test_environment_rights_by_environment``'s: Lee is an analyst in prod and an
administrator in dev.
"""

# Requirements: REQ-1539, REQ-1551

from __future__ import annotations

from tests.unit.test_environment_rights_by_environment import (  # noqa: F401 -- the fixture
    deployment,
)
from tests.unit.test_org_wide_changes_by_prod import _ask


async def test_the_users_page_reads_a_git_id_on_the_serving_environments_rights(
    deployment,  # noqa: F811
):
    """Lee manages people in dev alone. With a token issued for dev, Lee reads the list, one
    account and that account's git host username, as the page does on expanding a row; served by
    prod, where Lee is an analyst, none of them."""
    token = await deployment.token("lee", "dev", "org_admin")
    for path in ("/admin/users/", "/admin/users/ada", "/admin/users/ada/git-id"):
        answer = await _ask("lee", "GET", path, app=deployment.app, token=token)
        assert answer.status_code == 200, (path, answer.text)
        answer = await _ask("lee", "GET", path, app=deployment.app)
        assert answer.status_code == 403, (path, answer.text)
