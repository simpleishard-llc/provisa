# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3a1c52-9b84-4e0f-a6d1-2f5b8c0e9a41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The chart's PostgreSQL init.sql pre-creates the schemas of the org the app runs as.

The app reads ORG_ID from provisa.env and names its schemas with ``org_schema``. A role default
search_path naming another org's schema breaks unqualified statements under PgBouncer transaction
mode, so init.sql derives its names from the same ORG_ID value.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest
import yaml

from provisa.core.environments import org_schema
from tests.unit.test_helm_sizing import _REQUIRED, CHART


def _render_with(*sets: str) -> list[dict]:
    helm = shutil.which("helm")
    assert helm is not None, "the helm CLI is required to verify the chart"
    cmd = [helm, "template", "rel", str(CHART)]
    for s in (*_REQUIRED, *sets):
        cmd += ["--set", s]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return [d for d in yaml.safe_load_all(r.stdout) if d]


def _init_sql(docs: list[dict]) -> str:
    (cm,) = [
        d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "rel-init-sql"
    ]
    return cm["data"]["init.sql"]


def _app_org_id(docs: list[dict]) -> str:
    (dep,) = [
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "rel-provisa"
    ]
    (c,) = [c for c in dep["spec"]["template"]["spec"]["containers"] if c["name"] == "provisa"]
    (org,) = [e["value"] for e in c["env"] if e["name"] == "ORG_ID"]
    return org


def _assert_matches(docs: list[dict], org_id: str) -> None:
    assert _app_org_id(docs) == org_id
    sql = _init_sql(docs)
    created = set(re.findall(r"CREATE SCHEMA IF NOT EXISTS (\w+);", sql))
    assert {org_schema(org_id), org_schema(org_id, suffix="_mv_cache")} <= created
    assert not {c for c in created if c.startswith("org_")} - {
        org_schema(org_id),
        org_schema(org_id, suffix="_mv_cache"),
    }
    (path,) = re.findall(r"ALTER USER provisa SET search_path TO (\w+), public;", sql)
    assert path == org_schema(org_id)


def test_default_init_sql_schemas_match_the_apps_org_schema():
    docs = _render_with()
    _assert_matches(docs, _app_org_id(docs))


@pytest.mark.parametrize("org", ["root", "acme"])
def test_init_sql_follows_a_configured_org_id(org):
    _assert_matches(_render_with(f"provisa.env.ORG_ID={org}"), org)
