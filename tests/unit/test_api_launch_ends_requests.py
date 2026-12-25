# Copyright (c) 2026 Kenneth Stott
# Canary: 38e27089-7be4-4d33-9d2f-b587529053aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every command that starts the API has a stop end its open requests after a set time, so the
shutdown that writes the audit records runs before the process is killed (REQ-2410)."""

# Requirements: REQ-2410

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_API = re.compile(r"[\"' ](main:app|provisa\.api\.app:create_app)[\"' ]")


def _launches(text: str) -> list[str]:
    """Each command of ``text`` that starts the API: from the application's name to the end of the
    command, over the lines it goes on."""
    found = []
    for named in _API.finditer(text):
        line = text[text.rfind("\n", 0, named.start()) + 1 : named.start()]
        if (
            line.lstrip().startswith("#")
            or "uvicorn" not in text[named.start() - 80 : named.start()]
        ):
            continue
        if re.search(r"p(grep|kill) ", line):
            continue
        rest = text[named.start() :]
        # A list of words ends with its bracket, a shell's or PowerShell's line where it does.
        listed = named.group(0)[-1] == '"'
        end = re.search(r"\]" if listed else r"(?<!\\)\n", rest)
        found.append(rest if end is None else rest[: end.start()])
    return found


@pytest.mark.parametrize(
    ("path", "launches"),
    [
        ("Dockerfile", 1),
        ("Dockerfile.dev", 1),
        ("docker-compose.app.yml", 1),
        ("helm/provisa/templates/provisa-deployment.yaml", 1),
        ("packaging/linux/first-launch.sh", 4),
        ("packaging/windows/provisa-native.ps1", 1),
        ("scripts/provisa", 1),
        ("start-ui.sh", 1),
        ("start-ui-install.sh", 2),
    ],
)
def test_every_launch_of_the_api_ends_open_requests_after_ten_seconds(path, launches):
    """Before what waits for the process kills it: Kubernetes at 30 s (REQ-2410)."""
    found = _launches((_REPO / path).read_text())
    assert len(found) == launches, found
    for command in found:
        assert re.search(r"--timeout-graceful-shutdown[\"',\s]+10\b", command), command


def test_a_sandbox_child_ends_open_requests_well_before_its_supervisor_kills_it(monkeypatch):
    from provisa import sandbox_supervisor

    monkeypatch.setenv("PROVISA_SANDBOX_CHILD_HOST", "127.0.0.1")
    monkeypatch.delenv("PROVISA_SANDBOX_TLS_CERT", raising=False)
    monkeypatch.delenv("PROVISA_SANDBOX_TLS_KEY", raising=False)
    argv = sandbox_supervisor.uvicorn_command("org", 8001)
    assert argv[argv.index("--timeout-graceful-shutdown") + 1] == "5"
