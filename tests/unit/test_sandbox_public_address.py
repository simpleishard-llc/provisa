# Copyright (c) 2026 Kenneth Stott
# Canary: f6b84913-41cf-4ce0-86ed-2a1786889433
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A sandbox's subject IRIs start with its own address (REQ-2135, REQ-1276, REQ-2006).

A demo sandbox (an ``sbx<hex>`` org) is reached at its own host, ``sbx<hex>.<base>``, under the
deployment's declared base domain. Its IRI base is that address: the deployment's public address
(server.public_url, written by the deploy for the sandbox tier) addressed to the sandbox, by the
rule an org's own origin follows. No visitor sets it, and SPARQL in the sandbox answers with IRIs
under the sandbox's address instead of refusing for a missing one."""

# Requirements: REQ-2135, REQ-1276, REQ-2006

from __future__ import annotations

import re
from pathlib import Path

import pytest

from provisa.core import deployment_settings, settings_registry
from provisa.core.request_context import current_org, reset_current_org, set_current_org
from provisa.gql.iri import IriBaseUnset, iri_base, subject_iri

_REPO = Path(__file__).resolve().parents[2]
_SITE = "https://cloud.provisa.dev"
_SANDBOX = "sbx0a1b2c3d"


@pytest.fixture
def plane(control_plane, monkeypatch):
    """The test's platform plane, bound as the deployment's, with no public address anywhere."""
    monkeypatch.setattr(deployment_settings, "_db", None)
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.delenv("PROVISA_PUBLIC_URL", raising=False)
    monkeypatch.delenv("PROVISA_LOCAL_ADDRESS", raising=False)
    monkeypatch.setattr(settings_registry, "_config", {})
    deployment_settings.bind(control_plane.platform)
    return control_plane.platform


@pytest.fixture
def acting(monkeypatch):
    """Binds an org as the one this work is for, as the auth middleware does per request."""
    tokens = []

    def _bind(org_id: str) -> None:
        tokens.append(set_current_org(org_id))

    yield _bind
    for token in reversed(tokens):
        reset_current_org(token)


def test_a_sandbox_reached_at_its_own_host_gets_that_address_as_its_iri_base(
    plane, acting, monkeypatch
):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", _SITE)
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
    acting(_SANDBOX)
    base = iri_base()
    assert base == f"https://{_SANDBOX}.provisa.dev"
    assert subject_iri(base, "reviews", "review", [7]) == (
        f"https://{_SANDBOX}.provisa.dev/id/reviews/review/7"
    )


def test_the_sandbox_address_keeps_the_deployment_scheme_and_port(plane, acting, monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", "http://cloud.provisa.test:8443/")
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.test")
    acting(_SANDBOX)
    assert iri_base() == f"http://{_SANDBOX}.provisa.test:8443"


def test_a_regions_sandbox_is_addressed_at_its_own_host_too(plane, acting, monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", _SITE)
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
    acting("sbxreu0a1b2c3d")
    assert iri_base() == "https://sbxreu0a1b2c3d.provisa.dev"


def test_an_ordinary_org_under_the_declared_base_gets_its_own_host(plane, acting, monkeypatch):
    # REQ-1276: every org is reached at <org>.<declared base>, so every org's IRIs start there,
    # not only a sandbox's.
    monkeypatch.setenv("PROVISA_PUBLIC_URL", _SITE)
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
    acting("acme")
    assert iri_base() == "https://acme.provisa.dev"


def test_two_orgs_under_one_declared_base_get_distinct_own_host_bases(plane, acting, monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", _SITE)
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
    acting("acme")
    acme = iri_base()
    acting("globex")
    globex = iri_base()
    assert (acme, globex) == ("https://acme.provisa.dev", "https://globex.provisa.dev")
    assert subject_iri(acme, "sales", "order", [1]) != subject_iri(globex, "sales", "order", [1])


def test_work_for_no_org_keeps_the_deployment_address(plane, monkeypatch):
    # An apex or control-plane request that names no org (REQ-1276) binds none.
    monkeypatch.setenv("PROVISA_PUBLIC_URL", _SITE)
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
    token = current_org.set(None)
    try:
        assert iri_base() == _SITE
    finally:
        current_org.reset(token)


def test_an_ordinary_org_of_a_deployment_that_declares_no_base_keeps_its_address(
    plane, acting, monkeypatch
):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", "https://data.example.com/")
    monkeypatch.delenv("VITE_ORG_BASE_DOMAIN", raising=False)
    acting("acme")
    assert iri_base() == "https://data.example.com"


def test_a_deployment_that_declares_no_base_domain_has_one_address(plane, acting, monkeypatch):
    # REQ-1276: with no declared base no host names an org, so the sandbox is reached at the
    # deployment's one address and its IRIs start there.
    monkeypatch.setenv("PROVISA_PUBLIC_URL", "http://localhost:8001")
    monkeypatch.delenv("VITE_ORG_BASE_DOMAIN", raising=False)
    acting(_SANDBOX)
    assert iri_base() == "http://localhost:8001"


def test_a_sandbox_still_refuses_when_the_deployment_sets_no_address(plane, acting, monkeypatch):
    monkeypatch.setenv("VITE_ORG_BASE_DOMAIN", "provisa.dev")
    acting(_SANDBOX)
    with pytest.raises(IriBaseUnset):
        iri_base()


def test_the_cloud_deploy_sets_the_public_address_of_each_sandbox_tier():
    """The deploy, not a visitor, gives the sandbox tiers their public address: without it every
    sandbox's SPARQL page refused for a missing server.public_url (cloud, 2026-11-30)."""
    overlay = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    for service in ("provisa-sandbox:", "provisa-sandbox-regions:"):
        block = overlay.split(f"  {service}\n", 1)[1].split("\n  provisa-", 1)[0]
        assert 'PROVISA_PUBLIC_URL: "${SITE}"' in block, service


def test_the_cloud_deploy_sets_the_public_address_of_the_api():
    """Every org the API serves is addressed under the declared base, so the API needs the
    deployment's public address to build each org's own-host IRI base (REQ-2135, REQ-1276)."""
    overlay = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    block = overlay.split("  provisa:\n", 1)[1].split("\n  provisa-", 1)[0]
    assert 'PROVISA_PUBLIC_URL: "${SITE}"' in block


def test_terraform_saas_exports_the_public_address_beside_the_base_domain():
    main = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
    # The control plane is cloud.<tls_domain>, the zone org hosts live under (VITE_ORG_BASE_DOMAIN).
    assert 'export PROVISA_PUBLIC_URL="https://cloud.${var.tls_domain}"' in main


def test_first_launch_forwards_the_public_address_to_every_api_it_gives_the_base_domain():
    """first-launch.sh persists the variable into the node's env file, and every API container it
    gives the base domain (the UI server builds no IRI) receives the public address beside it."""
    launch = (_REPO / "packaging" / "linux" / "first-launch.sh").read_text()
    forwarded = 'PROVISA_PUBLIC_URL: "\\${PROVISA_PUBLIC_URL:-}"'
    base = 'VITE_ORG_BASE_DOMAIN: "\\${VITE_ORG_BASE_DOMAIN:-}"'
    parts = re.split(r"\n  ([a-z0-9-]+):\n", launch)
    apis = [name for name, body in zip(parts[1::2], parts[2::2]) if base in body]
    assert len(apis) >= 3
    for name, body in zip(parts[1::2], parts[2::2]):
        if base in body and name != "provisa-ui":
            assert forwarded in body, name
    persisted = launch.split("for var in PROVISA_IDP", 1)[1].split("; do", 1)[0]
    assert "PROVISA_PUBLIC_URL" in persisted.split()
