# Copyright (c) 2026 Kenneth Stott
# Canary: 1c8983a6-c1c1-4edc-84d6-7304b688bf05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Helm chart's served UI, operator TLS and protocol ports (REQ-1256, REQ-1257, REQ-1258).

Rendered with the real ``helm template``; the documents are parsed and the stated behaviour is
read from them.
"""

# Requirements: REQ-1256, REQ-1257, REQ-1258

from __future__ import annotations

from tests.unit.test_helm_auth import _LOCAL, _documents, _render


def _docs(*extra: str) -> list[dict]:
    rendered = _render(*_LOCAL, *extra)
    assert rendered.returncode == 0, rendered.stderr
    return _documents(rendered.stdout)


def _named(docs: list[dict], kind: str, name: str) -> dict:
    return next(d for d in docs if d.get("kind") == kind and d["metadata"]["name"] == name)


def _container(deployment: dict, name: str) -> dict:
    (c,) = [c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == name]
    return c


def _env(container: dict) -> dict[str, str]:
    return {e["name"]: e.get("value") for e in container.get("env", [])}


def test_ui_deployment_and_service_serve_the_spa_on_3000_and_proxy_the_api_service():
    docs = _docs("tls.enabled=false")
    ui = _container(_named(docs, "Deployment", "rel-provisa-ui"), "provisa-ui")
    assert ui["command"][:3] == ["uvicorn", "provisa.ui_server:app", "--host"]
    assert ui["command"][ui["command"].index("--port") + 1] == "3000"
    assert {p["containerPort"] for p in ui["ports"]} == {3000}
    assert _env(ui)["PROVISA_API_URL"] == "http://rel-provisa:8000"
    svc = _named(docs, "Service", "rel-provisa-ui")
    assert [(p["port"], p["targetPort"]) for p in svc["spec"]["ports"]] == [(3000, 3000)]
    assert svc["spec"]["selector"] == {"app": "provisa-ui"}


def test_ui_api_url_is_https_when_tls_is_enabled():
    docs = _docs("tls.enabled=true")
    ui = _container(_named(docs, "Deployment", "rel-provisa-ui"), "provisa-ui")
    assert _env(ui)["PROVISA_API_URL"] == "https://rel-provisa:8000"


def test_tls_enabled_wires_cert_secret_env_flags_and_https_probes_into_api_and_ui():
    docs = _docs("tls.enabled=true", "tls.secretName=operator-cert")
    api_dep = _named(docs, "Deployment", "rel-provisa")
    ui_dep = _named(docs, "Deployment", "rel-provisa-ui")
    api = _container(api_dep, "provisa")
    ui = _container(ui_dep, "provisa-ui")
    env = _env(api)
    assert env["PROVISA_TLS_CERT"] == "/app/certs/tls.crt"
    assert env["PROVISA_TLS_KEY"] == "/app/certs/tls.key"
    for dep, c in ((api_dep, api), (ui_dep, ui)):
        cmd = c["command"]
        assert cmd[cmd.index("--ssl-certfile") + 1] == "/app/certs/tls.crt"
        assert cmd[cmd.index("--ssl-keyfile") + 1] == "/app/certs/tls.key"
        mounts = [m for m in c["volumeMounts"] if m["mountPath"] == "/app/certs"]
        assert [m["name"] for m in mounts] == ["tls-certs"]
        volumes = {v["name"]: v for v in dep["spec"]["template"]["spec"]["volumes"]}
        assert volumes["tls-certs"]["secret"]["secretName"] == "operator-cert"
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        assert api[probe]["httpGet"]["path"] == "/health"
        assert api[probe]["httpGet"]["scheme"] == "HTTPS", probe


def test_tls_disabled_renders_no_cert_wiring_and_http_probes():
    docs = _docs("tls.enabled=false")
    api_dep = _named(docs, "Deployment", "rel-provisa")
    ui_dep = _named(docs, "Deployment", "rel-provisa-ui")
    api = _container(api_dep, "provisa")
    ui = _container(ui_dep, "provisa-ui")
    assert "PROVISA_TLS_CERT" not in _env(api)
    assert "PROVISA_TLS_KEY" not in _env(api)
    for dep, c in ((api_dep, api), (ui_dep, ui)):
        assert "--ssl-certfile" not in c.get("command", [])
        assert "--ssl-keyfile" not in c.get("command", [])
        assert "tls-certs" not in {
            v["name"] for v in dep["spec"]["template"]["spec"].get("volumes", [])
        }
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        assert api[probe]["httpGet"]["scheme"] == "HTTP", probe


def test_provisa_service_exposes_every_protocol_beside_api_and_flight():
    docs = _docs()
    svc = _named(docs, "Service", "rel-provisa")
    ports = {p["name"]: p["port"] for p in svc["spec"]["ports"]}
    assert ports == {
        "http": 8000,
        "pgwire": 5439,
        "bolt": 7687,
        "mcp": 8009,
        "grpc": 50051,
    }
    for p in svc["spec"]["ports"]:
        assert p["targetPort"] == p["port"]
    flight = _named(docs, "Service", "rel-provisa-flight")
    assert [p["port"] for p in flight["spec"]["ports"]] == [8815]


def test_a_disabled_protocol_is_not_exposed():
    docs = _docs("provisa.protocols.bolt.enabled=false")
    svc = _named(docs, "Service", "rel-provisa")
    assert "bolt" not in {p["name"] for p in svc["spec"]["ports"]}
    assert "pgwire" in {p["name"] for p in svc["spec"]["ports"]}
