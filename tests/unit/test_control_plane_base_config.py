# Copyright (c) 2026 Kenneth Stott
# Canary: b0f3463e-c48d-4ed6-8bb9-077f9f801686
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-2387: the control-plane role of a multitenant deployment (gcp-saas) started without the demo
boots from config/provisa-control-plane-base.yaml: the shared base's system domains, roles and
authentication, and no PostgreSQL source. Native and Docker installs keep the shared base."""

# Requirements: REQ-2387, REQ-2400

from __future__ import annotations

import re
from pathlib import Path

import yaml

from provisa.core.config_loader import parse_config_dict

_REPO = Path(__file__).resolve().parents[2]
_SHARED = _REPO / "config" / "provisa-install-base.yaml"
_CONTROL_PLANE = _REPO / "config" / "provisa-control-plane-base.yaml"

# What exists in the shared base only for its sample PostgreSQL source.
_PG_SOURCE = "pet-store-pg"
# REQ-2400: the install runs with domains off, so the source's table sits in the default domain.
_PG_DOMAIN = "default"
_PG_ROLE = "pet_analyst"


def _env_names(text: str) -> set[str]:
    return set(re.findall(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)", text))


def test_the_control_plane_base_parses_with_no_source_login_and_names_no_postgresql(monkeypatch):
    """gcp-saas sets no source login on the control-plane node; every variable the file names is
    unset here, so it boots on what the deployment exports or the file's own defaults."""
    text = _CONTROL_PLANE.read_text()
    for name in _env_names(text) | {"PROVISA_SOURCE_PG_PASSWORD", "POSTGRES_HOST"}:
        monkeypatch.delenv(name, raising=False)
    cfg = parse_config_dict(yaml.safe_load(text))
    assert cfg.sources == []


def test_the_control_plane_base_is_the_shared_base_without_its_postgresql_source():
    """The two cannot drift: every element of the shared base that is not its sample PostgreSQL
    source, or the domain, table or role that exist only for it, is in the control-plane base."""
    shared = yaml.safe_load(_SHARED.read_text())
    assert [s["id"] for s in shared["sources"]] == [_PG_SOURCE]
    expected = dict(shared)
    expected["sources"] = [s for s in shared["sources"] if s["id"] != _PG_SOURCE]
    expected["domains"] = [d for d in shared["domains"] if d["id"] != _PG_DOMAIN]
    expected["tables"] = [t for t in shared["tables"] if t["source_id"] != _PG_SOURCE]
    expected["roles"] = [r for r in shared["roles"] if r["id"] != _PG_ROLE]
    # The role exists only for the PostgreSQL source's domain.
    pg_role = next(r for r in shared["roles"] if r["id"] == _PG_ROLE)
    assert pg_role["domain_access"] == [_PG_DOMAIN]
    assert yaml.safe_load(_CONTROL_PLANE.read_text()) == expected


def test_the_image_bakes_and_a_cloud_deploy_ships_the_control_plane_base():
    assert "config/provisa-control-plane-base.yaml" in (_REPO / "Dockerfile").read_text()
    deploy = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    files = deploy[
        deploy.index('CONFIG_FILES="') : deploy.index('"\n', deploy.index('CONFIG_FILES="'))
    ]
    assert "provisa-control-plane-base.yaml" in files.split()
