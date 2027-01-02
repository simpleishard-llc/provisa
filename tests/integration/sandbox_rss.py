# Copyright (c) 2026 Kenneth Stott
# Canary: 69c0f79a-f188-4755-9889-e57c533685b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A sandbox tier process's resident memory, as the supervised walk measures it, and its budget
(REQ-2006, amended 2026-11-30: a process per demo template and per visitor sandbox).

The budget is the sandbox VM's (terraform/gcp-saas: e2-standard-8, 32 GB) shared out:

- the VM's other residents, ~6.5 GB: the demos' shared and per-demo stores (~2 GB measured
  2026-10-16, Elasticsearch, Neo4j, MongoDB, Kafka, Qdrant, PostgreSQL), the regions tier's two API
  nodes (~0.9 GB each) and their two PostgreSQL servers, the supervisor, the OS and Docker, and
  1.5 GB the kernel keeps for page cache;
- which leaves 25.5 GB for the supervisor's children: ``sandbox.max_concurrent`` (10) sandboxes,
  each with room to grow by its engine's ``sandbox.memory_limit`` (256 MB) past its idle size, and
  ``sandbox.template_builds_at_once`` (2) templates landing;
- 10 x (1.0 + 0.256) + 2 x 1.2 = 14.96 GB, so 10.5 GB for the process kept for the next open
  (Supervisor.keep_next) and the templates held between their sandboxes' opens: 9 of them at
  :data:`CHILD_RSS_BUDGET_MB`.

Every template process of the tier kept resident (30 demos, PROVISA_DEMO_BUNDLES) would need 30 GB
at that size: the templates the VM holds are bounded, not all of them.
"""

# Requirements: REQ-2006

from __future__ import annotations

from typing import Any

import psutil

#: An idle template's or sandbox's process, and a sandbox's after its tour, in MB of RSS.
CHILD_RSS_BUDGET_MB = 1000
#: A template's process at its peak while its demo lands, in MB of RSS.
LANDING_RSS_BUDGET_MB = 1200


def rss_mb(pid: int) -> float:
    """``pid``'s resident memory in MB (psutil's RSS), as supervised-rss.json records it."""
    return round(psutil.Process(pid).memory_info().rss / (1024 * 1024), 1)


def memory_breakdown(pid: int, top: int = 12) -> dict[str, Any]:
    """``pid``'s memory by kind, in MB: the platform's counters (on Linux ``uss``, the memory the
    process alone holds, and ``pss``, its share of what it shares, which sum across processes as
    RSS does not), and its resident memory by mapping, the ``top`` largest (a shared library's
    path, ``[heap]``, or ``""`` for anonymous memory)."""
    process = psutil.Process(pid)
    counters = {
        name: round(value / (1024 * 1024), 1)
        for name, value in process.memory_full_info()._asdict().items()
    }
    by_mapping: dict[str, float] = {}
    for mapping in process.memory_maps(grouped=True):
        by_mapping[mapping.path] = by_mapping.get(mapping.path, 0.0) + mapping.rss
    largest = sorted(by_mapping.items(), key=lambda item: item[1], reverse=True)[:top]
    return {
        "counters": counters,
        "by_mapping": {path: round(rss / (1024 * 1024), 1) for path, rss in largest},
    }
