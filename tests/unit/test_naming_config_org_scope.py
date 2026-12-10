# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b6c1d-9f42-4a7e-b5d0-2c71e4f8a6b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One org, one schema on every node: an org's naming is read from its own settings only.

Nightly ui-e2e-trino 48375492514: the Trino node built org ``e2e`` (the core node's org) with
the Trino node's config file, which sets no ``naming.domain_prefix``, while the core node built
the same org with its own file's ``domain_prefix: true``: one org, two schemas. The file's naming
is written into the org's settings when the org is seeded from it, and every build reads the
org's settings, never a node's file."""

# Requirements: REQ-1327, REQ-1669

from pathlib import Path

import pytest

from provisa.compiler import naming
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
    overrides: dict = {}
    monkeypatch.setattr(request_context, "acting_org_overrides", lambda: overrides)
    monkeypatch.setattr(naming, "acting_org_overrides", lambda: overrides)
    naming.configure(gql="apollo_graphql", sql="snake")
    return app_schema_build, overrides


def _build_as(org_id: str, resolve):
    token = set_current_org(org_id)
    try:
        return resolve(None)
    finally:
        request_context.current_org.reset(token)


@pytest.mark.parametrize("org_id", [NODE_ORG, OTHER_ORG])
def test_an_org_with_no_naming_of_its_own_takes_none_from_the_nodes_file(node, org_id):
    app_schema_build, _overrides = node
    domain_prefix, raw = _build_as(org_id, app_schema_build._resolve_naming_config)
    assert domain_prefix is False
    # the file's other settings are still the deployment's
    assert raw is not None and raw["naming"]["domain_prefix"] is True


@pytest.mark.parametrize("org_id", [NODE_ORG, OTHER_ORG])
def test_a_build_leaves_the_module_conventions_alone(node, org_id):
    app_schema_build, _overrides = node
    _build_as(org_id, app_schema_build._resolve_naming_config)
    token = set_current_org(org_id)
    try:
        assert naming.active_gql_convention() == "apollo_graphql"
    finally:
        request_context.current_org.reset(token)


@pytest.mark.parametrize("org_id", [NODE_ORG, OTHER_ORG])
def test_an_org_takes_its_own_domain_prefix(node, org_id):
    app_schema_build, overrides = node
    overrides["naming"] = {"domain_prefix": True}
    domain_prefix, _raw = _build_as(org_id, app_schema_build._resolve_naming_config)
    assert domain_prefix is True


def test_an_orgs_single_domain_mode_turns_its_prefix_off(node):
    app_schema_build, overrides = node
    overrides["naming"] = {"domain_prefix": True, "use_domains": False}
    domain_prefix, _raw = _build_as(NODE_ORG, app_schema_build._resolve_naming_config)
    assert domain_prefix is False


def test_an_org_with_no_convention_falls_back_to_the_module_default(node):
    """The module default, never a node's file convention (hasura_graphql here)."""
    app_schema_build, _overrides = node
    _build_as(NODE_ORG, app_schema_build._resolve_naming_config)
    token = set_current_org(NODE_ORG)
    try:
        assert naming.active_gql_convention() == "apollo_graphql"
        assert naming.active_sql_convention() == "snake"
    finally:
        request_context.current_org.reset(token)


def test_an_orgs_own_convention_is_its_settings(node):
    _app_schema_build, overrides = node
    overrides["naming"] = {"convention": "hasura_graphql", "sql_convention": "snake"}
    token = set_current_org(OTHER_ORG)
    try:
        assert naming.active_gql_convention() == "hasura_graphql"
    finally:
        request_context.current_org.reset(token)
