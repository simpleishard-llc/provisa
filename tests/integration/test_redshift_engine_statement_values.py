# Copyright (c) 2026 Kenneth Stott
# Canary: e1ff9d11-2ce7-4cc2-9c47-4cffd1dd2467
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: Redshift as the engine runs a statement with its values (REQ-913), on the run's own
Serverless workgroup (redshift_cluster.py), deleted when the run ends and read back gone."""

# Requirements: REQ-913

from __future__ import annotations

import os
from urllib.parse import quote

import pytest

from tests.integration import engine_statement_values as values
from tests.integration.redshift_cluster import (
    have_aws_creds,
    redshift_cluster,  # noqa: F401 -- imported for pytest fixture discovery
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_redshift,
    pytest.mark.requires_warehouse,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not have_aws_creds(),
        reason=(
            "No AWS credentials for the ephemeral Redshift lane (AWS-only, billable, not "
            "self-provisionable on this host); set REDSHIFT_AWS_ACCESS_KEY_ID / "
            "REDSHIFT_AWS_SECRET_ACCESS_KEY in .env"
        ),
    ),
]


async def test_redshift_as_the_engine_runs_a_statement_with_its_values(
    redshift_cluster,  # noqa: F811 -- pytest resolves the fixture by parameter name
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = os.environ
    monkeypatch.setenv(
        "PROVISA_ENGINE_URL",
        f"redshift+psycopg2://{env['REDSHIFT_USER']}:{quote(env['REDSHIFT_PASSWORD'], safe='')}"
        f"@{env['REDSHIFT_HOST']}:{env['REDSHIFT_PORT']}/{env['REDSHIFT_DATABASE']}",
    )
    assert await values.answers("redshift") == values.expected("redshift")
