# Copyright (c) 2026 Kenneth Stott
# Canary: 0c6e9a52-7d1b-4f38-b2e4-91a5d3c8f706
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2284 (from REQ-1040): an org's Trino resource-group limits follow its tier.

trino_setup.py generates resource-groups.json: one group per org under its tier, each tier with
its own limits, and the untiered group (an org with no tier set, REQ-1066) apart from them. A
statement names its org and that org's tier in its Trino ``source``, which is what the selectors
read.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from provisa.api import trino_setup
from provisa.control_plane.entitlements import Tier, UnknownTierError
from provisa.federation.trino_lifecycle import engine_source

REPO = Path(__file__).resolve().parents[2]


def _selected_group(config: dict, *, user: str, source: str | None) -> str | None:
    """The group Trino's file-based manager would pick: the first selector whose every
    condition matches, with named groups of the source pattern substituted in."""
    for selector in config["selectors"]:
        variables = {"USER": user}
        if "user" in selector and not re.fullmatch(selector["user"], user):
            continue
        if "source" in selector:
            pattern = re.sub(r"\(\?<(?![=!])", "(?P<", selector["source"])
            matched = re.fullmatch(pattern, source or "")
            if matched is None:
                continue
            variables.update(matched.groupdict())
        group = selector["group"]
        for name, value in variables.items():
            group = group.replace("${" + name + "}", value)
        return group
    return None


def _group(config: dict, path: str) -> dict:
    """The group definition at dotted ``path`` (template names, as written in the file)."""
    groups = config["rootGroups"]
    found: dict = {}
    for name in path.split("."):
        found = next(g for g in groups if g["name"] == name)
        groups = found.get("subGroups", [])
    return found


def _limits(group: dict) -> tuple[float, int, int]:
    return (
        float(group["softMemoryLimit"].rstrip("%")),
        group["hardConcurrencyLimit"],
        group["maxQueued"],
    )


class TestTheConfigIsGeneratedByTier:
    def test_every_tier_has_a_group_of_its_own(self):
        config = trino_setup.resource_groups_config()
        for tier in Tier:
            assert (
                _selected_group(config, user="provisa", source=engine_source("acme", tier.value))
                == f"global.tier-{tier.value}.tenant-acme"
            )

    def test_an_org_with_no_tier_runs_in_the_untiered_group(self):
        config = trino_setup.resource_groups_config()
        assert _selected_group(config, user="provisa", source=engine_source("acme", None)) == (
            "global.tenant-acme"
        )

    def test_limits_rise_with_the_tier(self):
        config = trino_setup.resource_groups_config()
        free, standard, premium = (
            _limits(_group(config, f"global.tier-{t}.tenant-${{tenant}}"))
            for t in ("free", "standard", "premium")
        )
        for low, high in ((free, standard), (standard, premium)):
            assert all(a < b for a, b in zip(low, high)), (low, high)

    def test_the_limits_are_the_tier_table(self):
        config = trino_setup.resource_groups_config()
        for tier, limits in trino_setup.TIER_TENANT_LIMITS.items():
            group = _group(config, f"global.tier-{tier.value}.tenant-${{tenant}}")
            assert _limits(group) == (
                float(limits.soft_memory_limit.rstrip("%")),
                limits.hard_concurrency_limit,
                limits.max_queued,
            )

    def test_an_org_named_like_a_tier_is_not_placed_in_that_tier(self):
        """``provisa/free`` is the untiered org ``free``, not a tier: the tier selectors need both
        segments, so no org can name its way into another's group."""
        config = trino_setup.resource_groups_config()
        assert _selected_group(config, user="provisa", source="provisa/free") == (
            "global.tenant-free"
        )
        assert _selected_group(config, user="provisa", source="provisa/gold/acme") is None

    def test_the_checked_in_file_is_the_generated_one(self):
        """Docker Compose, the Helm chart and the k8s provisioner mount trino/etc/resource-groups.json;
        it must be exactly what trino_setup.py generates."""
        assert (REPO / "trino" / "etc" / "resource-groups.json").read_text() == (
            trino_setup.resource_groups_json()
        )


class TestTheSourceCarriesTheTier:
    def test_a_tiered_org_names_its_tier(self):
        assert engine_source("acme", "premium") == "provisa/premium/acme"

    def test_an_untiered_org_names_only_itself(self):
        assert engine_source("acme", None) == "provisa/acme"

    def test_an_unknown_tier_is_refused(self):
        with pytest.raises(UnknownTierError, match="gold"):
            engine_source("acme", "gold")


def test_write_trino_config_writes_the_generated_file(tmp_path, monkeypatch):
    """The file the engine mounts is rendered with the rest of its config."""
    root = tmp_path / "trino"
    (root / "etc" / "worker").mkdir(parents=True)
    monkeypatch.setenv("PROVISA_TRINO_ETC_DIR", str(root))
    cfg = tmp_path / "provisa.yaml"
    cfg.write_text(yaml.safe_dump({"fault_tolerant_execution": False, "jvm_heap_gb": 6}))
    trino_setup.write_trino_config(str(cfg))
    written = (root / "etc" / "resource-groups.json").read_text()
    assert written == trino_setup.resource_groups_json()


def test_a_statement_names_the_active_orgs_tier():
    """The source every Flight statement carries is the active org's, with its tier."""
    from provisa.federation.trino_lifecycle import statement_source

    state = SimpleNamespace(active_org_id="acme", active_org_tier="standard")
    assert statement_source(state) == "provisa/standard/acme"


def test_the_flight_session_names_the_active_orgs_tier(monkeypatch):
    """On the shared engine the bound terminal is the deployment org's; the session a statement
    runs in names the org it is for, and that org's tier."""
    import provisa.executor.trino as trino_policy
    from provisa.federation.backend import TrinoBackend
    from provisa.federation.engine import build_trino_engine

    monkeypatch.setattr(trino_policy, "_trino_query_timeout", lambda: 120)
    state = SimpleNamespace(
        engine_conn_kwargs={"source": "provisa/deployment", "catalog": "system", "schema": "s"},
        engine_session_hints={},
        active_engine_endpoint=None,
        active_isolated_org=None,
        active_org_id="acme",
        active_org_tier="free",
    )
    context = TrinoBackend(build_trino_engine())._flight_context(state, None, None)
    assert context.source == "provisa/free/acme"


def test_a_runtime_whose_tier_was_never_read_is_refused():
    from provisa.api.app import AppState
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core.request_context import current_org

    state = AppState.__new__(AppState)

    class _Registry:
        def get(self, key):
            return OrgRuntime(org_id="acme")

    state.__dict__["org_registry"] = _Registry()
    token = current_org.set("acme")
    try:
        with pytest.raises(RuntimeError, match="tier of org 'acme' was not read"):
            _ = state.active_org_tier
    finally:
        current_org.reset(token)
