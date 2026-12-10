# Copyright (c) 2026 Kenneth Stott
# Canary: b8adcce2-5b0d-4aa0-bc36-56fa0a3cf7b8
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a remote GraphQL source the configuration declares has its built-in code recorded
when the configuration is applied, so the first table registered on it writes nothing to the
model after its build reads the ``model`` stamp (REQ-2267, REQ-1914).

Recorded only by the schema build (codesource.attach._prepare_dev), the build after the first
registration wrote the code onto the source's row after loading its stamp: the control plane then
held a newer stamp than the runtime, and the config watcher rebuilt it between two plain reads.

A real isolated server (DuckDB engine, its own Postgres control plane) starts from a configuration
declaring the source -- the test's own GraphQL server in this process -- with no table; a table is
registered on it as a steward registers one, and the server's runtime is then loaded at the stamp
its control plane holds."""

# Requirements: REQ-2267, REQ-1914

from __future__ import annotations

import httpx
import pytest
import yaml

from tests.integration.test_graphql_remote_row_materialize import _Remote


pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ROLE = "org_admin"
_HEADERS = {"X-Provisa-Role": _ROLE}


@pytest.fixture(scope="module")
def remote():
    served = _Remote()
    yield served
    served.close()


@pytest.fixture(scope="module")
def server(remote, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    config = {
        "auth": {"provider": "none"},
        "naming": {"domain_prefix": False, "rules": []},
        "domains": [{"id": "music", "description": "Music"}],
        "roles": [],
        "sources": [
            {"id": "declared", "type": "graphql_remote", "path": remote.url, "cache_ttl": 300}
        ],
        "tables": [],
    }
    path = tmp_path_factory.mktemp("builtin_code_recorded") / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = IsolatedServer(
        "builtin_code_recorded", engine="duckdb", config=str(path), control_plane="own"
    )
    srv.start(timeout=240)
    try:
        yield srv
    finally:
        srv.stop_process()


def _model_stamp(srv) -> dict:
    """The ``model`` stamp the server's runtime was loaded at and the one its control plane
    holds (REQ-1914)."""
    resp = httpx.get(f"{srv.base_url}/health", timeout=30)
    assert resp.status_code == 200, resp.text
    return resp.json()["config"]["model"]


def test_the_first_table_on_a_declared_source_leaves_the_model_stamp_as_loaded(server):
    mutation = (
        'mutation { registerTable(input: { sourceId: "declared", domainId: "music", '
        'schemaName: "graphql", tableName: "albums", cacheTtl: 300, columns: ['
        f'{{ name: "id", visibleTo: ["{_ROLE}"], isPrimaryKey: true }}, '
        f'{{ name: "title", visibleTo: ["{_ROLE}"] }}] }}) {{ success message code }} }}'
    )
    resp = httpx.post(
        f"{server.base_url}/admin/graphql", json={"query": mutation}, headers=_HEADERS, timeout=60
    )
    assert resp.status_code == 200, resp.text
    assert "errors" not in resp.json(), resp.text
    registered = resp.json()["data"]["registerTable"]
    assert registered["success"], registered
    # The registration's build wrote nothing to the model: the runtime is loaded at the stamp the
    # control plane holds.
    stamp = _model_stamp(server)
    assert stamp["loaded"] == stamp["stored"], stamp
