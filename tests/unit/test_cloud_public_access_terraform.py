# Copyright (c) 2026 Kenneth Stott
# Canary: 3e54482b-9a21-420f-bab5-1b8ecb608fb0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""cloud.provisa.dev and its demos are for the public (maintainer 2026-12-19), read from the
Terraform source: the protocol ports and the front door's wake are open to a public range of their
own, while admin access (ssh, the front door's status port) stays on the admin's address. ``terraform``
is not run: the blocks are extracted and their stated arguments asserted."""

# Requirements: REQ-1333, REQ-1334

from __future__ import annotations

import re
from pathlib import Path

_TF = Path(__file__).parents[2] / "terraform" / "gcp-saas"
_MAIN = (_TF / "main.tf").read_text()
_VARS = (_TF / "variables.tf").read_text()

#: https://www.cloudflare.com/ips-v4, read 2026-12-19.
_CLOUDFLARE_IPV4 = [
    "173.245.48.0/20",
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "141.101.64.0/18",
    "108.162.192.0/18",
    "190.93.240.0/20",
    "188.114.96.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "162.158.0.0/15",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "172.64.0.0/13",
    "131.0.72.0/22",
]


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


def _source_ranges(resource: str) -> str:
    body = _block(_MAIN, f'resource "google_compute_firewall" "{resource}"')
    match = re.search(r"^\s*source_ranges\s*=\s*(.+)$", body, re.MULTILINE)
    assert match, f"{resource} states no source_ranges"
    return match.group(1).strip()


def _default_list(variable: str) -> list[str]:
    body = _block(_VARS, f'variable "{variable}"')
    match = re.search(r"default\s*=\s*\[(.*?)\]", body, re.DOTALL)
    assert match, f"{variable} has no list default"
    return re.findall(r'"([^"]+)"', match.group(1))


def test_the_protocol_ports_admit_the_public_range():
    assert _source_ranges("protocols") == "var.public_cidrs"


def test_the_public_range_defaults_to_everyone():
    assert _default_list("public_cidrs") == ["0.0.0.0/0"]


def test_the_front_door_wakes_for_every_address_the_protocols_rule_admits():
    """A visitor the firewall lets in and the front door then drops gets nothing: the two lists are one."""
    config = _MAIN[_MAIN.index("front_door_config = jsonencode(") :]
    assert re.search(r"activity_cidrs\s*=\s*var\.public_cidrs\b", config)


def test_the_status_port_admits_the_admin_and_cloudflare_only():
    ranges = _source_ranges("front_door_status")
    assert ranges == "concat(compact([var.admin_cidr]), var.cloudflare_cidrs)"
    assert "public_cidrs" not in ranges


def test_the_cloudflare_ranges_are_the_published_ipv4_list():
    assert _default_list("cloudflare_cidrs") == _CLOUDFLARE_IPV4


def test_ssh_admits_iap_and_the_admin_only():
    assert _source_ranges("ssh") == "[local.iap_tcp_forwarding_cidr, var.admin_cidr]"
    assert re.search(r'iap_tcp_forwarding_cidr\s*=\s*"35\.235\.240\.0/20"', _MAIN)


def test_no_rule_still_reads_the_retired_client_list():
    """client_cidrs fed public and admin access alike; the next apply closed the public ports again."""
    assert "client_cidrs" not in _MAIN
    assert 'variable "client_cidrs"' not in _VARS


def test_the_cost_guard_still_holds_the_coordinator_to_its_daily_hours():
    guard = _MAIN[_MAIN.index("cost_guard_config = jsonencode(") :]
    assert re.search(r"var\.coordinator_daily_max_hours", guard)
