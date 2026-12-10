# Copyright (c) 2026 Kenneth Stott
# Canary: 6d37a219-e1c9-4d07-90d2-283e303c4a17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The GCP SaaS front door's recovery and DNS (REQ-1779, REQ-1240), read from the Terraform
source. ``terraform`` is not run: the blocks are extracted and their stated arguments asserted."""

# Requirements: REQ-1779, REQ-1240

from __future__ import annotations

import re
from pathlib import Path

_TF = Path(__file__).parents[2] / "terraform" / "gcp-saas"
_MAIN = (_TF / "main.tf").read_text()
_DNS = (_TF / "dns.tf").read_text()


def _block(text: str, header: str) -> str:
    """The brace-balanced body of the block that starts at ``header``."""
    start = text.index(header)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at : i + 1]
    raise AssertionError(f"unbalanced block {header}")


def test_front_door_vm_restarts_and_migrates_across_host_failure_and_maintenance():
    vm = _block(_MAIN, 'resource "google_compute_instance" "front_door"')
    sched = _block(vm, "scheduling")
    assert re.search(r"automatic_restart\s*=\s*true", sched)
    assert re.search(r'on_host_maintenance\s*=\s*"MIGRATE"', sched)
    assert "preemptible" not in vm and "provisioning_model" not in vm


def test_front_door_vm_keeps_the_shared_static_ip_whenever_it_is_recreated():
    vm = _block(_MAIN, 'resource "google_compute_instance" "front_door"')
    access = _block(_block(vm, "network_interface"), "access_config")
    assert re.search(r"nat_ip\s*=\s*google_compute_address\.shared\.address", access)
    # The address is a reserved static resource of its own, not an ephemeral one.
    assert 'resource "google_compute_address" "shared"' in _MAIN


def test_front_door_proxy_process_is_supervised_by_a_restart_always_unit():
    vm = _block(_MAIN, 'resource "google_compute_instance" "front_door"')
    assert "Restart=always" in vm
    assert "ExecStart=/usr/bin/python3 /opt/provisa-front-door/proxy.py" in vm
    assert "systemctl enable provisa-front-door" in vm


def test_dns_records_for_cloud_and_the_org_wildcard_are_dns_only_at_the_front_door_ip():
    for name, label in (("control_plane", "cloud"), ("org_wildcard", "*")):
        rec = _block(_DNS, f'resource "cloudflare_record" "{name}"')
        assert re.search(rf'name\s*=\s*"{re.escape(label)}"', rec)
        assert re.search(r'type\s*=\s*"A"', rec)
        assert re.search(r"content\s*=\s*google_compute_address\.shared\.address", rec)
        assert re.search(r"proxied\s*=\s*false", rec), f"{label} must be DNS-only (grey cloud)"


def test_dns_manages_no_record_for_the_proxied_marketing_names():
    names = re.findall(
        r'name\s*=\s*"([^"]+)"',
        "\n".join(
            _block(_DNS, f'resource "cloudflare_record" "{n}"')
            for n in ("control_plane", "org_wildcard")
        ),
    )
    assert names == ["cloud", "*"]
    assert "load_balancer" not in _DNS.lower().replace("l4 lb", "")
