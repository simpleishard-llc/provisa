# Copyright (c) 2026 Kenneth Stott
# Canary: 4066053a-ac1a-4e11-9a73-5c757cc0b0fd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The chart's TLS certificate source: an existing Secret, or a cert-manager issuer (REQ-2289).

Rendered with the real ``helm template``; the documents are parsed and the stated behaviour is
read from them.
"""

# Requirements: REQ-2289, REQ-1259

from __future__ import annotations

from tests.unit.test_helm_auth import _LOCAL, _documents, _render

_ISSUER = "tls.certManager.issuer.name=corp-ca"


def _docs(*extra: str) -> list[dict]:
    rendered = _render(*_LOCAL, *extra)
    assert rendered.returncode == 0, rendered.stderr
    return _documents(rendered.stdout)


def _certificates(docs: list[dict]) -> list[dict]:
    return [d for d in docs if d["kind"] == "Certificate"]


def _mounted_secret(docs: list[dict], deployment: str, container: str) -> str:
    """The Secret the container sees at /app/certs, where its TLS flags read the pair."""
    (dep,) = [d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == deployment]
    pod = dep["spec"]["template"]["spec"]
    (c,) = [c for c in pod["containers"] if c["name"] == container]
    (mount,) = [m for m in c["volumeMounts"] if m["mountPath"] == "/app/certs"]
    (volume,) = [v for v in pod["volumes"] if v["name"] == mount["name"]]
    return volume["secret"]["secretName"]


def test_an_issuer_renders_a_certificate_whose_secret_the_api_and_ui_mount():
    docs = _docs(_ISSUER, "tls.secretName=issued-cert")
    (cert,) = _certificates(docs)
    assert cert["apiVersion"] == "cert-manager.io/v1"
    assert cert["metadata"]["name"] == "rel-provisa-tls"
    assert cert["spec"]["issuerRef"] == {
        "name": "corp-ca",
        "kind": "Issuer",
        "group": "cert-manager.io",
    }
    assert cert["spec"]["secretName"] == "issued-cert"
    assert _mounted_secret(docs, "rel-provisa", "provisa") == "issued-cert"
    assert _mounted_secret(docs, "rel-provisa-ui", "provisa-ui") == "issued-cert"


def test_the_certificate_covers_every_service_the_pods_serve_tls_on():
    (cert,) = _certificates(_docs(_ISSUER))
    namespace = "default"
    assert set(cert["spec"]["dnsNames"]) == {
        f"{service}{suffix}"
        for service in ("rel-provisa", "rel-provisa-flight", "rel-provisa-ui")
        for suffix in (
            "",
            f".{namespace}",
            f".{namespace}.svc",
            f".{namespace}.svc.cluster.local",
        )
    }


def test_the_ingress_host_is_covered_when_the_ingress_is_enabled():
    (cert,) = _certificates(
        _docs(_ISSUER, "ingress.enabled=true", "ingress.host=data.corp.example")
    )
    assert "data.corp.example" in cert["spec"]["dnsNames"]


def test_a_disabled_ui_is_not_named_in_the_certificate():
    (cert,) = _certificates(_docs(_ISSUER, "provisa.ui.enabled=false"))
    assert not [n for n in cert["spec"]["dnsNames"] if n.startswith("rel-provisa-ui")]


def test_the_operators_dns_names_replace_the_derived_ones():
    """A public ACME issuer refuses cluster-internal names, so the list has to be replaceable."""
    (cert,) = _certificates(_docs(_ISSUER, "tls.certManager.dnsNames={data.corp.example}"))
    assert cert["spec"]["dnsNames"] == ["data.corp.example"]


def test_issuer_kind_group_and_lifetimes_are_the_operators():
    (cert,) = _certificates(
        _docs(
            _ISSUER,
            "tls.certManager.issuer.kind=AWSPCAClusterIssuer",
            "tls.certManager.issuer.group=awspca.cert-manager.io",
            "tls.certManager.duration=2160h",
            "tls.certManager.renewBefore=360h",
        )
    )
    assert cert["spec"]["issuerRef"] == {
        "name": "corp-ca",
        "kind": "AWSPCAClusterIssuer",
        "group": "awspca.cert-manager.io",
    }
    assert cert["spec"]["duration"] == "2160h"
    assert cert["spec"]["renewBefore"] == "360h"


def test_lifetimes_left_empty_are_cert_managers_own():
    (cert,) = _certificates(_docs(_ISSUER))
    assert "duration" not in cert["spec"]
    assert "renewBefore" not in cert["spec"]


def test_without_an_issuer_the_existing_secret_is_used_and_nothing_is_issued():
    docs = _docs("tls.secretName=operator-cert")
    assert _certificates(docs) == []
    assert _mounted_secret(docs, "rel-provisa", "provisa") == "operator-cert"
    assert _mounted_secret(docs, "rel-provisa-ui", "provisa-ui") == "operator-cert"
    assert "operator-cert" not in {d["metadata"]["name"] for d in docs if d["kind"] == "Secret"}


def test_tls_disabled_issues_no_certificate():
    assert _certificates(_docs(_ISSUER, "tls.enabled=false")) == []
