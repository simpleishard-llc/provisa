# Copyright (c) 2026 Kenneth Stott
# Canary: 918bc33b-e9da-44b3-af98-51bc5be403b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: Redshift as the engine answers an interval, a JSON value and a date or time Python's
calendar does not hold, at the top level (REQ-1867, REQ-2167, REQ-2171), on the run's own Serverless
workgroup (redshift_cluster.py), deleted when the run ends."""

# Requirements: REQ-1867, REQ-2167, REQ-2171

from __future__ import annotations

import datetime
import os
from urllib.parse import quote

import pytest

from tests.integration import engine_psycopg2_reads as reads
from tests.integration.redshift_cluster import (
    have_aws_creds,
    redshift_cluster,  # noqa: F401 -- imported for pytest fixture discovery
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_redshift,
    pytest.mark.requires_warehouse,
    pytest.mark.skipif(
        not have_aws_creds(),
        reason=(
            "No AWS credentials for the ephemeral Redshift lane (AWS-only, billable, not "
            "self-provisionable on this host); set REDSHIFT_AWS_ACCESS_KEY_ID / "
            "REDSHIFT_AWS_SECRET_ACCESS_KEY in .env"
        ),
    ),
]

#: It has no JSON type and no infinite date, reads the end of a day as the start of one, and
#: answers an array of intervals NULL: its arrays are SUPER values, which hold none.
_OTHERWISE: reads.Otherwise = {
    **dict.fromkeys(("json", "jsonb", "json string"), "refused 42704"),
    **dict.fromkeys(("infinite date", "past infinite date"), "refused 22007"),
    "interval array": None,
    "end of the day": datetime.time(0, 0),
}


def test_redshift(
    redshift_cluster,  # noqa: F811 -- pytest resolves the fixture by parameter name
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = os.environ
    monkeypatch.setenv(
        "PROVISA_ENGINE_URL",
        f"redshift+psycopg2://{env['REDSHIFT_USER']}:{quote(env['REDSHIFT_PASSWORD'], safe='')}"
        f"@{env['REDSHIFT_HOST']}:{env['REDSHIFT_PORT']}/{env['REDSHIFT_DATABASE']}",
    )
    said = reads.differences("redshift", _OTHERWISE)
    assert not said, "\n".join(said)
