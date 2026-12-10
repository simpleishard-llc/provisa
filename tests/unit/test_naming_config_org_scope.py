# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b6c1d-9f42-4a7e-b5d0-2c71e4f8a6b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An org a node builds for another takes its naming from that org, never from the node's file.

Nightly ui-e2e-trino 48375492514: the Trino node built org ``e2e`` (the core node's org) with
the Trino node's config file, which sets no ``naming.domain_prefix``, while the core node built
the same org with its own file's ``domain_prefix: true``: one org, two schemas."""

# Requirements: REQ-1327, REQ-1669

from pathlib import Path

import pytest

from provisa.core import request_context
from provisa.core.request_context import set_current_org

NODE_ORG = "node_org"
OTHER_ORG = "other_org"


@pytest.fixture
def node(tmp_path: Path, monkeypatch):
    """A node whose own org is NODE_ORG and whose config file prefixes domains and names
    GraphQL fields in the hasura convention."""
    from provisa.api import app_schema_build
    from provisa.api.app import state

    cfg = tmp_path / "provisa.yaml"
    cfg.write_text("naming:\n  domain_prefix: true\n  convention: hasura_graphql\n")
    monkeypatch.setattr(app_schema_build, "config_path_str", lambda: str(cfg))
    monkeypatch.setattr(state, "_org_id", NODE_ORG)
    monkeypatch.setattr(state, "global_gql_naming_convention", "apollo_graphql")
    overrides: dict = {}
    monkeypatch.setattr(request_context, "acting_org_overrides", lambda: overrides)
    return app_schema_build, state, overrides


def _build_as(org_id: str, resolve):
    token = set_current_org(org_id)
    try:
        return resolve(None)
    finally:
        request_context.current_org.reset(token)


def test_another_org_with_no_naming_of_its_own_takes_none_from_the_nodes_file(node):
    app_schema_build, _state, _overrides = node
    domain_prefix, raw = _build_as(OTHER_ORG, app_schema_build._resolve_naming_config)
    assert domain_prefix is False
    # the file's other settings are still the deployment's
    assert raw is not None and raw["naming"]["domain_prefix"] is True


def test_another_orgs_build_leaves_the_nodes_conventions_alone(node):
    app_schema_build, state, _overrides = node
    _build_as(OTHER_ORG, app_schema_build._resolve_naming_config)
    assert state.global_gql_naming_convention == "apollo_graphql"


def test_another_org_takes_its_own_domain_prefix(node):
    app_schema_build, _state, overrides = node
    overrides["naming"] = {"domain_prefix": True}
    domain_prefix, _raw = _build_as(OTHER_ORG, app_schema_build._resolve_naming_config)
    assert domain_prefix is True


def test_the_nodes_own_org_takes_the_nodes_file(node):
    app_schema_build, state, _overrides = node
    domain_prefix, _raw = _build_as(NODE_ORG, app_schema_build._resolve_naming_config)
    assert domain_prefix is True
    assert state.global_gql_naming_convention != "apollo_graphql"


def test_the_nodes_own_org_setting_wins_over_the_file(node):
    app_schema_build, _state, overrides = node
    overrides["naming"] = {"domain_prefix": False}
    domain_prefix, _raw = _build_as(NODE_ORG, app_schema_build._resolve_naming_config)
    assert domain_prefix is False
