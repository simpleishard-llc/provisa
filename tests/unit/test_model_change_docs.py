# Copyright (c) 2026 Kenneth Stott
# Canary: 21853d8e-f0d7-43de-87a9-c7bf25190191
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1914: the pages say how a model change reaches production, checked against the setting
they describe."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from provisa.core import settings_registry
from provisa.core.config_watch import INTERVAL_SETTING

_ROOT = Path(__file__).resolve().parents[2]
_DOCS = _ROOT / "docs"
_CHART = _ROOT / "helm" / "provisa" / "templates"
_DEPLOY = "Changing a production model"
_RUNNING = "Changing the model of a running server"
# Every language of the docs: English at the root, each translation in its own folder.
_LANGUAGES = ["", *sorted(p.parent.name for p in (_DOCS / "i18n").glob("*/.tm.json"))]


def _page(language: str, page: str) -> str:
    return (_DOCS / language / page).read_text()


def _anchor(heading: str) -> str:
    return heading.lower().replace(" ", "-")


def _section() -> str:
    text = (_DOCS / "environments.md").read_text()
    heading = f"\n## {_DEPLOY}\n"
    assert text.count(heading) == 1
    return re.split(r"^## ", text.split(heading, 1)[1], maxsplit=1, flags=re.M)[0]


def test_production_changes_by_deployment_and_a_restart() -> None:
    practice = _section().split(f"### {_RUNNING}\n", 1)[0]
    steps = re.findall(r"^\d\. (\w+)", practice, flags=re.M)
    assert steps == ["Make", "Promote", "Deploy", "Restart"]
    assert "supported practice for production" in practice


def test_a_running_server_s_change_is_stated_with_the_setting_s_own_default() -> None:
    running = _section().split(f"### {_RUNNING}\n", 1)[1]
    setting = settings_registry.setting(INTERVAL_SETTING)
    assert f"{setting.default:g} seconds by default" in running
    assert setting.config_path is not None
    assert f"`{'.'.join(setting.config_path)}`" in running
    assert "may finish under the model it began with" in running


@pytest.mark.parametrize(
    "page", ["admin.md", "how-to-scale.md", "install-host.md", "access-model.md"]
)
def test_the_pages_that_speak_of_changes_link_the_practice(page: str) -> None:
    assert f"(environments.md#{_anchor(_DEPLOY)})" in (_DOCS / page).read_text()


def test_grpc_reference_promises_no_more_than_the_interval() -> None:
    text = (_DOCS / "api-reference.md").read_text()
    assert "described by the next call" not in text
    assert f"(environments.md#{_anchor(_RUNNING)})" in text


def test_the_features_page_promises_no_more_than_the_interval() -> None:
    features = yaml.safe_load((_DOCS / "arch" / "features.yaml").read_text())
    (text,) = (
        " ".join(p["text"].split())
        for f in features
        for p in f["paragraphs"]
        if p["id"] == "high-availability-multi-worker"
    )
    assert "before the next request is served" not in text
    assert "reaches every worker and every instance within the propagation interval" in text
    assert text in (_DOCS / "features.md").read_text()


def _chart_name(template: str, kind: str) -> str:
    """The name the chart gives its first ``kind`` in ``template``, installed as the page says."""
    install = re.search(r"helm install (\S+) helm/provisa/", (_DOCS / "deployment.md").read_text())
    assert install is not None
    name = re.search(
        rf"^kind: {kind}\nmetadata:\n  name: (.+)$", (_CHART / template).read_text(), flags=re.M
    )
    assert name is not None
    return name[1].replace("{{ .Release.Name }}", install[1])


@pytest.mark.parametrize("language", _LANGUAGES)
@pytest.mark.parametrize("page", ["deployment.md", "environments.md"])
def test_the_kubectl_commands_name_the_chart_s_deployment(page: str, language: str) -> None:
    named = set(re.findall(r"kubectl .*\bdeployment/(\S+)", _page(language, page)))
    assert named == {_chart_name("provisa-deployment.yaml", "Deployment")}


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_port_forward_names_the_chart_s_service(language: str) -> None:
    named = set(re.findall(r"kubectl .*\bsvc/(\S+)", _page(language, "deployment.md")))
    assert named == {_chart_name("provisa-service.yaml", "Service")}


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_health_check_speaks_the_protocol_the_chart_serves(language: str) -> None:
    tls = yaml.safe_load((_CHART.parent / "values.yaml").read_text())["tls"]["enabled"]
    template = (_CHART / "provisa-deployment.yaml").read_text()
    assert "scheme: {{ if .Values.tls.enabled }}HTTPS{{ else }}HTTP{{ end }}" in template
    assert "{{- if .Values.tls.enabled }}" in template.split('command: ["uvicorn"', 1)[0]
    check = re.search(
        r"kubectl port-forward svc/\S+ (\d+):\d+ .*\n\s+curl (.*/health)",
        _page(language, "deployment.md"),
    )
    assert check is not None
    # The chart serves the certificate it is given, which is not issued for localhost.
    expected = "-k https" if tls else "http"
    assert check[2] == f"{expected}://localhost:{check[1]}/health"


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_config_update_replaces_the_file_the_chart_mounts(language: str) -> None:
    command = re.search(
        r"kubectl create configmap (\S+) \\\n\s+--from-file=([^=\s]+)=",
        _page(language, "deployment.md"),
    )
    assert command is not None
    assert command[1] == _chart_name("provisa-configmap.yaml", "ConfigMap")
    assert f"\n  {command[2]}: |\n" in (_CHART / "provisa-configmap.yaml").read_text()


def test_the_restart_command_is_documented_for_the_installs_that_have_it() -> None:
    section = (_DOCS / "deployment.md").read_text().split("\n## CLI Commands\n", 1)[1]
    section = section.split("\n### ", 1)[0]
    assert "provisa restart " in section
    for cli, dispatch in (
        ("scripts/provisa", "    restart) "),
        ("packaging/windows/provisa-native.ps1", "  'restart' {"),
        ("packaging/windows/provisa-container.ps1", "  'restart' {"),
    ):
        assert dispatch in (_ROOT / cli).read_text(), cli
    # The pip-installed command has no restart: the page gives its own way.
    assert 'add_parser("restart"' not in (_ROOT / "provisa" / "cli.py").read_text()
    assert "`provisa run`" in section


@pytest.mark.parametrize("language", _LANGUAGES)
def test_the_restart_table_gives_pip_its_own_way(language: str) -> None:
    rows = [r for r in _page(language, "environments.md").splitlines() if r.startswith("| ")]
    (restart,) = [r for r in rows if "`provisa restart`" in r]
    assert "`install.sh`" in restart
    assert "pip" not in restart
    (pip,) = [r for r in rows if r.startswith("| pip |")]
    assert "[`provisa run`](cli.md)" in pip


@pytest.mark.parametrize("language", _LANGUAGES[1:])
def test_a_translation_s_links_to_the_practice_land_on_it(language: str) -> None:
    environments = _page(language, "environments.md")
    for heading in (_DEPLOY, _RUNNING):
        anchor = _anchor(heading)
        assert environments.count(f"{{: #{anchor} }}\n") == 1
        assert f"(environments.md#{anchor})" in _page(language, "admin.md")
    assert f"(environments.md#{_anchor(_RUNNING)})" in _page(language, "api-reference.md")
