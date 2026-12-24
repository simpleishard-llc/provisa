# Copyright (c) 2026 Kenneth Stott
# Canary: 6467fec3-2ea4-4b4f-9ad0-88c0cf3cc854
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OpenAPI source's built-in code calls the address the source was given (REQ-2267, REQ-2265).

The address is the source's own: its row's ``base_url``, as a configuration gives it. A spec whose
first server is a path (OpenMetadata's ``/api``), read from a file, names no host; a source given
an address is called there, and only a source given none is called at its spec's server."""

# Requirements: REQ-2267, REQ-2265

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from provisa.codesource import attach
from provisa.codesource.bundle import BundleRefused
from provisa.codesource.builtin import _openapi_config
from provisa.openapi.code_source import OpenAPICode, write_code

pytestmark = pytest.mark.unit

GIVEN = "http://127.0.0.1:8585/api"


def _spec(tmp_path, server: str) -> str:
    path = tmp_path / "spec.json"
    path.write_text(
        json.dumps(
            {
                "openapi": "3.0.0",
                "info": {"title": "Catalog", "version": "1"},
                "servers": [{"url": server}],
                "paths": {
                    "/v1/tables": {
                        "get": {
                            "operationId": "listTables",
                            "responses": {"200": {"description": "ok"}},
                        }
                    }
                },
            }
        )
    )
    return str(path)


def _written(tmp_path, server: str, base_url: str | None) -> str:
    directory = tmp_path / "code"
    write_code(directory, **_openapi_config("om", _spec(tmp_path, server), {}, base_url))
    return OpenAPICode.load(directory).base_url


def test_a_source_given_an_address_is_called_there_not_at_its_specs_relative_server(tmp_path):
    assert _written(tmp_path, "/api", GIVEN) == GIVEN


def test_a_source_given_no_address_is_called_at_its_specs_server(tmp_path):
    assert _written(tmp_path, "http://catalog.test/api", None) == "http://catalog.test/api"


async def test_a_config_declared_source_is_written_with_its_rows_address(monkeypatch):
    """The startup seed of a config-declared built-in source is given its row's address."""
    seeded: dict = {}

    async def _seed(source_id, source_type, mapping, path, ctx, limits, *, base_url):
        seeded[source_id] = base_url
        raise BundleRefused("stop", "stop after the seed", source=source_id)

    async def _context(_state):
        return SimpleNamespace(org_id="acme")

    from provisa.codesource import source as code_source
    from provisa.federation import codehost_connectors
    from provisa.federation.codehost_connectors import DuckDBCodeHostConnector

    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(attach, "seed_config_declared_builtin", _seed)
    state = SimpleNamespace(
        runtime_sources={
            "om": {"type": "openapi", "mapping": {}, "path": "/specs/om.json", "base_url": GIVEN}
        },
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(scan_connectors={"openapi": DuckDBCodeHostConnector("openapi")})
        ),
        tables=[{"source_id": "om", "schema_name": "catalog", "table_name": "list_tables"}],
        model_db=None,
        config=SimpleNamespace(graphql_remote=None),
    )
    await attach._prepare_dev(state)
    assert seeded == {"om": GIVEN}


def test_an_env_reference_in_the_address_is_resolved_before_the_code_is_written(
    tmp_path, monkeypatch
):
    """The code is run in a host with PATH only (codesource.worker.private_environment), so an
    ``${env:...}`` in the address is the server's to resolve: the code holds the address the
    server's environment gives, never the reference (the storefront demo's shipping API)."""
    monkeypatch.setenv("SHOP_SHIPPING_HOST", "shipping.internal")
    monkeypatch.setenv("SHOP_SHIPPING_PORT", "4180")
    given = "http://${env:SHOP_SHIPPING_HOST:-localhost}:${env:SHOP_SHIPPING_PORT:-29680}/v1"
    assert _written(tmp_path, "/api", given) == "http://shipping.internal:4180/v1"


def test_a_whole_address_env_reference_is_resolved_before_the_code_is_written(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SHOP_PETSTORE_BASE_URL", "http://127.0.0.1:18080/api/v3")
    given = "${env:SHOP_PETSTORE_BASE_URL:-http://petstore-mock:8080/api/v3}"
    assert _written(tmp_path, "/api", given) == "http://127.0.0.1:18080/api/v3"
