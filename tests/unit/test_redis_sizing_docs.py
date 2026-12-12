# Copyright (c) 2026 Kenneth Stott
# Canary: 62455d9a-b22d-46ff-8d92-f4727ce9bbcd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: the operator guidance on sizing Redis for large GraphQL answers, checked against the
code and the chart it describes."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from provisa.api.admin.types import CacheStatsType
from provisa.cache.parts import IN_FLIGHT_TTL

_ROOT = Path(__file__).resolve().parents[2]
_DOCS = _ROOT / "docs"
_HEADING = "### Size Redis for large GraphQL answers\n"
_LINK = "configuration.md#size-redis-for-large-graphql-answers"


def _section() -> str:
    text = (_DOCS / "configuration.md").read_text()
    assert text.count(_HEADING) == 1
    return re.split(r"^## ", text.split(_HEADING, 1)[1], maxsplit=1, flags=re.M)[0]


def test_the_section_states_each_rule_of_the_store() -> None:
    section = _section()
    for fact in ("streams at any size", "`maxmemory`", "scale it vertically", "swap"):
        assert fact in section, fact
    past = section.split("**What happens past `maxmemory`.**", 1)[1].split("\n\n", 1)[0]
    assert "still receives the whole answer" in past
    assert "not cached" in past


def test_the_expiry_of_abandoned_lists_is_the_store_s() -> None:
    assert f"expire after {IN_FLIGHT_TTL // 60} minutes" in _section()


def test_the_cache_stats_fields_named_exist() -> None:
    fields = CacheStatsType.__annotations__
    for camel in ("usedMemoryBytes", "maxMemoryBytes", "evictedKeys"):
        assert camel in _section()
        assert re.sub(r"([A-Z])", lambda m: "_" + m[1].lower(), camel) in fields


def test_the_shipped_redis_limits_are_the_ones_stated() -> None:
    chart = yaml.safe_load((_ROOT / "helm" / "provisa" / "values.yaml").read_text())["redis"]
    limit = re.fullmatch(r"(\d+)Mi", chart["resources"]["limits"]["memory"])
    assert limit is not None
    percent = chart["maxmemoryPercent"]
    deployment = (_DOCS / "deployment.md").read_text()
    assert f"memory limit of {limit[1]} MiB" in deployment
    assert f"`maxmemory` of {int(limit[1]) * percent // 100} MiB" in deployment
    compose = yaml.safe_load((_ROOT / "docker-compose.core.yml").read_text())["services"]["redis"]
    default = re.fullmatch(r"\$\{PROVISA_REDIS_MEMORY_MB:-(\d+)\}m", compose["mem_limit"])
    assert default is not None
    section = _section()
    assert f"| `redis.resources.limits.memory` | {limit[1]} MiB |" in section
    assert f"| `PROVISA_REDIS_MEMORY_MB` | {default[1]} MiB |" in section
    assert f"{percent}% of the container's memory limit" in section


def test_the_section_states_the_policy_and_what_a_full_redis_does() -> None:
    section = _section()
    assert "`maxmemory-policy` to `noeviction`" in section
    assert "refuses writes" in section


def test_the_scaling_redirect_and_api_pages_point_to_it() -> None:
    for page in ("how-to-scale.md", "deployment.md", "architecture.md", "api-reference.md"):
        assert _LINK in (_DOCS / page).read_text(), page
