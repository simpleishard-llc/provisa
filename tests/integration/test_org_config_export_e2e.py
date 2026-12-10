# Copyright (c) 2026 Kenneth Stott
# Canary: 622eb766-a879-4475-b609-8fd9c80459d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1304: the org's configuration is handed back before the org is deleted -- through a started
server's HTTP API.

A person creates an org of their own and configures it (a domain and a role only that org has).
Before deleting it, its org_admin downloads the org's live config YAML: an attachment named for the
org, carrying that org's model (its domain and its role -- not Provisa's standard roles, which no
config file declares, REQ-2155), on a deployment whose live config export is
off -- the download is a standalone snapshot, not the opt-in patch surface. The deletion then goes
through, and the org is gone with its configuration.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-1304

from __future__ import annotations

import time

import pytest
import yaml

from tests.integration import tenancy_e2e_support as tenancy

pytestmark = [pytest.mark.integration]

_ORG = "carolco"
_DOMAIN = "carolonly"
_ROLE = "carol_reader"


@pytest.fixture(scope="module")
def server():
    boot = tenancy.boot_server()
    try:
        yield boot
    finally:
        boot.cleanup()


def _ready(server, token: str, org_id: str) -> None:
    deadline = time.monotonic() + 300
    while True:
        status, record = tenancy.call(server, "GET", f"/admin/orgs/{org_id}/status", token=token)
        assert status == 200, tenancy.said(server, "org status", status, record)
        if record["provisioning_state"] != "provisioning":
            break
        assert time.monotonic() < deadline, tenancy.said(server, "never ready", status, record)
        time.sleep(1)
    assert record["provisioning_state"] == "ready", tenancy.said(server, "org", status, record)


def test_the_org_admin_downloads_the_orgs_config_and_then_deletes_it(server):
    operator = tenancy.operator_token(server)
    tenancy.register(server, operator, "founder", "founder@hq.test")
    tenancy.register(server, operator, "carol", "carol@carolco.test")
    founder = tenancy.sign_in(server, "founder")
    claimed = tenancy.claim_platform_admin(server, founder)
    # The claim seats the founder in the deployment's org (REQ-1296); deployment settings are
    # an act in that org, so the call names it.
    assert claimed["org_id"] == server.org_id, claimed

    # The deployment's live config export is off: the opt-in patch surface answers it is disabled.
    # A held control-plane role acts only when the request names it (REQ-2060).
    status, body = tenancy.call(
        server,
        "GET",
        "/admin/config/diff",
        token=founder,
        org=server.org_id,
        role="platform_admin",
    )
    assert (status, body["code"]) == (404, "settings.live_export_disabled"), tenancy.said(
        server, "live export", status, body
    )

    # Carol creates an org of her own, and is its org_admin.
    carol = tenancy.sign_in(server, "carol")
    status, created = tenancy.call(
        server,
        "POST",
        "/admin/orgs/",
        token=carol,
        body={"id": _ORG, "name": "Carol Co", "include_demo": False},
    )
    assert status == 200, tenancy.said(server, "create the org", status, created)
    _ready(server, carol, _ORG)

    # She configures it: a domain only this org has.
    status, made = tenancy.call(
        server,
        "POST",
        "/admin/graphql",
        token=carol,
        org=_ORG,
        body={
            "query": f'mutation {{ createDomain(input: {{id: "{_DOMAIN}", '
            'description: "Carol Co only"}) { success message } }'
        },
    )
    assert status == 200, tenancy.said(server, "create the domain", status, made)
    assert made["data"]["createDomain"]["success"] is True, made

    # And a role of its own that reaches that domain.
    status, made = tenancy.call(
        server,
        "POST",
        "/admin/graphql",
        token=carol,
        org=_ORG,
        body={
            "query": f'mutation {{ createRole(input: {{id: "{_ROLE}", '
            f'description: "Reads Carol Co only.", capabilities: ["glossary_read"], '
            f'domainAccess: ["{_DOMAIN}"]}}) {{ success message }} }}'
        },
    )
    assert status == 200, tenancy.said(server, "create the role", status, made)
    assert made["data"]["createRole"]["success"] is True, made

    # Pressing delete first downloads the org's live config YAML.
    status, exported = tenancy.call(
        server, "GET", f"/admin/orgs/{_ORG}/config-export", token=carol, org=_ORG
    )
    assert status == 200, tenancy.said(server, "download the config", status, exported)
    assert isinstance(exported, str), exported
    config = yaml.safe_load(exported)
    assert _DOMAIN in {d["id"] for d in config["domains"]}, sorted(config)
    roles = {r["id"] for r in config["roles"]}
    # The org's own role is its configuration; the standard roles (org_admin among them) are
    # Provisa's and seeded into every store, so the export never carries them (REQ-2155).
    assert _ROLE in roles, config["roles"]
    assert "org_admin" not in roles, config["roles"]

    # Then the confirmed deletion goes through.
    status, deleted = tenancy.call(
        server, "DELETE", f"/admin/orgs/{_ORG}?confirm={_ORG}", token=carol, org=_ORG
    )
    assert (status, deleted) == (200, {"deleted": _ORG}), tenancy.said(
        server, "delete the org", status, deleted
    )

    # The org and its configuration are gone: the download was the last chance to take it.
    status, listed = tenancy.call(
        server, "GET", "/admin/orgs/", token=founder, role="platform_admin"
    )
    assert status == 200, tenancy.said(server, "list orgs", status, listed)
    assert _ORG not in {o["id"] for o in listed}, listed
