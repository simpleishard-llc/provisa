# Copyright (c) 2026 Kenneth Stott
# Canary: 8b5e1c27-4f93-4a0d-b6e2-53d9a7c1f048
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-014, REQ-018, REQ-1634): a second table named pets, registered through the admin in
another domain, leaves the default demo startable.

The default demo's relationships and its smoke row rule name pets by its bare name. Table names
are per domain (REQ-433), so an admin registers a table of the smoke check's PostgreSQL source in a
domain of their own under the name pets. The demo rebuilds from its configuration on every start
(REQ-1919): the restart re-applies those references, which keep meaning the demo's pets they are
stored against. The model written out names the demo's pets in full wherever the bare name reads
as two, and applying that file and starting again builds the same model."""

# Requirements: REQ-014, REQ-018, REQ-1634

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import REPO, Instance

# isolated: the instance is the smoke check's, which writes the demo's files and owns its ports.
pytestmark = [pytest.mark.integration, pytest.mark.isolated, pytest.mark.local_platform]

_ROLE = "org_admin"
_HEADERS = {"X-Provisa-Role": _ROLE}
_DOMAIN = "kennel"
_config_path: dict[str, Path] = {}


@pytest.fixture(scope="module")
def instance(tmp_path_factory) -> Iterator[Instance]:
    """The smoke check's instance of the default demo, on a copy of its configuration that the
    apply this test makes writes to."""
    from _pytest.monkeypatch import MonkeyPatch

    home = tmp_path_factory.mktemp("table_names_mean_their_domain")
    config = yaml.safe_load((REPO / smoke.CONFIG).read_text())
    config["includes"] = [str(REPO / "config" / "provisa-install.yaml")]
    path = home / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    _config_path["path"] = path
    mp = MonkeyPatch()
    mp.setattr(smoke, "CONFIG", str(path))
    try:
        yield from smoke.instance.__wrapped__()
    finally:
        mp.undo()


def _gql(inst: Instance, query: str, variables: dict | None = None) -> dict[str, Any]:
    r = httpx.post(
        f"{inst.url}/admin/graphql",
        json={"query": query, "variables": variables or {}},
        headers=_HEADERS,
        timeout=300,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "errors" not in body, body
    return body["data"]


def _live(inst: Instance) -> dict[str, Any]:
    r = httpx.get(f"{inst.url}/admin/config/live", headers=_HEADERS, timeout=300)
    assert r.status_code == 200, r.text
    return yaml.safe_load(r.text)


def _named_pets(cfg: dict[str, Any]) -> set[str]:
    """Every name the configuration's relationships and row rules give a table called pets."""
    names = {
        r.get(end)
        for r in cfg["relationships"]
        for end in ("source_table_id", "target_table_id", "via_table")
    } | {r.get("table_id") for r in cfg["rls_rules"]}
    return {n for n in names if n and (n == "pets" or n.endswith(".pets"))}


def _register_second_pets(inst: Instance) -> None:
    created = _gql(
        inst,
        "mutation($input: DomainInput!) { createDomain(input: $input) { success message } }",
        {"input": {"id": _DOMAIN}},
    )["createDomain"]
    assert created["success"], created
    outcomes = _gql(
        inst,
        "mutation($inputs: [TableInput!]!) { registerTables(inputs: $inputs) "
        "{ tableName result { success message } } }",
        {
            "inputs": [
                {
                    "sourceId": "smoke-pg",
                    "domainId": _DOMAIN,
                    "schemaName": "public",
                    "tableName": "smoke_unregistered_a",
                    "alias": "pets",
                    "columns": [
                        {"name": "id", "visibleTo": [_ROLE], "dataType": "integer"},
                        {"name": "label", "visibleTo": [_ROLE], "dataType": "varchar"},
                    ],
                }
            ]
        },
    )["registerTables"]
    assert all(o["result"]["success"] for o in outcomes), json.dumps(outcomes)


def test_a_second_pets_leaves_the_demo_startable_and_its_model_written_in_full(
    instance: Instance,
):
    assert _named_pets(_live(instance)) == {"pets"}
    _register_second_pets(instance)

    # The start re-applies the demo's configuration, whose references name pets bare.
    instance.restart_backend()
    written = _live(instance)
    (demo_pets,) = _named_pets(written)
    assert demo_pets.endswith(".pets") and not demo_pets.startswith("smoke-pg."), demo_pets
    admins = [t for t in written["tables"] if t.get("domain_id") == _DOMAIN]
    assert [(t["source_id"], t["table"], t.get("alias")) for t in admins] == [
        ("smoke-pg", "smoke_unregistered_a", "pets")
    ]

    # Applied as the deployment's file, the written model is the model the next start builds.
    r = httpx.put(
        f"{instance.url}/admin/config",
        content=yaml.safe_dump(written).encode(),
        headers=_HEADERS,
        timeout=600,
    )
    assert r.status_code == 200 and r.json()["success"], r.text
    instance.restart_backend()
    again = _live(instance)
    assert _named_pets(again) == {demo_pets}
    assert again["relationships"] == written["relationships"]
    assert again["rls_rules"] == written["rls_rules"]
