# Copyright (c) 2026 Kenneth Stott
# Canary: a59dd92e-14f6-4e49-a7cc-d29e4d01067e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo source whose containers do not start prints who holds the host ports it publishes.

Docker's "failed to bind host port 0.0.0.0:37474/tcp: address already in use" names no holder, so
run 51246647148 left the cause unknown."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

PROVISION = Path(__file__).resolve().parents[2] / "demo" / "sources" / "provision.py"
HOLDER = 'ESTAB 0 0 10.1.0.4:27474 140.82.112.22:443 users:(("Runner.Worker",pid=1902,fd=88))'
SS = "\n".join(
    [
        'LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=900,fd=3))',
        HOLDER,
        # the port of the OTHER end is no claim on this host's
        'ESTAB 0 0 127.0.0.1:40000 127.0.0.1:27687 users:(("node",pid=7,fd=9))',
        "LISTEN 0 511 [::]:80 [::]:*",
    ]
)


@pytest.fixture
def provision():
    spec = importlib.util.spec_from_file_location("provision", PROVISION)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _docker_that_cannot_bind(calls: list[list[str]], ss: subprocess.CompletedProcess):
    config = {
        "services": {
            "neo4j": {"ports": [{"published": "27474"}, {"published": "27687"}]},
            "sidecar": {},
        }
    }

    def run(cmd, **kwargs):
        calls.append(cmd)
        if "ss" in cmd:
            return ss
        if "config" in cmd:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(config), "")
        raise subprocess.CalledProcessError(1, cmd)

    return run


@pytest.mark.parametrize(
    ("ci", "ss_command"),
    [("true", ["sudo", "-n", "ss", "-Htanp"]), (None, ["ss", "-Htanp"])],
)
def test_a_failed_start_names_the_holder_and_still_fails(
    provision, monkeypatch, capsys, ci, ss_command
):
    calls: list[list[str]] = []
    ss = subprocess.CompletedProcess([], 0, SS, "")
    monkeypatch.setattr(provision.subprocess, "run", _docker_that_cannot_bind(calls, ss))
    monkeypatch.setattr(provision.sys, "platform", "linux")
    env = {"CI": ci} if ci else {}
    with pytest.raises(subprocess.CalledProcessError) as failed:
        provision.up(["neo4j"], "provisa-e2e", None, env, None)
    assert "up" in failed.value.cmd
    assert ss_command in calls
    err = capsys.readouterr().err
    assert err.splitlines() == [
        "sockets on the host ports 'neo4j' publishes [27474, 27687]:",
        HOLDER,
    ]


def test_an_ss_that_fails_says_so_and_the_start_still_fails(provision, monkeypatch, capsys):
    ss = subprocess.CompletedProcess([], 1, "", "sudo: a password is required\n")
    monkeypatch.setattr(provision.subprocess, "run", _docker_that_cannot_bind([], ss))
    monkeypatch.setattr(provision.sys, "platform", "linux")
    with pytest.raises(subprocess.CalledProcessError):
        provision.up(["neo4j"], "provisa-e2e", None, {"CI": "true"}, None)
    assert capsys.readouterr().err == "ss failed (1): sudo: a password is required\n"
