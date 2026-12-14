# Copyright (c) 2026 Kenneth Stott
# Canary: 274053b4-e914-4579-b785-f7022e1ee602
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-2006: a demo bundle whose config.yaml this Provisa refuses is never published.

cloud-dev, 2026-12-05: storefront's published bundle still declared ``relation_kind:
association``, a kind REQ-2371 retired, so every open of the demo failed in the template's seed
(demo_templates._demo_config -> parse_config_dict). scripts/check_demo.py's ``config`` check parses
a demo's config.yaml as that open does, and scripts/demo_bundle.py push refuses a bundle failing
it before anything reaches the registry."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

from provisa.core import demo_bundles as bundles

_REPO = Path(__file__).resolve().parents[2]
_STOREFRONT = _REPO / "demo" / "named" / "storefront"


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, _REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_demo = _script("check_demo")
demo_bundle = _script("demo_bundle")


def _storefront(tmp_path: Path, *, kind: str | None = None) -> Path:
    """A copy of the storefront demo, its ``related`` relationships declared as ``kind``."""
    home = tmp_path / "storefront"
    shutil.copytree(_STOREFRONT, home)
    if kind is not None:
        config = home / "config.yaml"
        text = config.read_text()
        assert "relation_kind: related" in text
        config.write_text(text.replace("relation_kind: related", f"relation_kind: {kind}"))
    return home


def test_a_config_with_a_retired_relation_kind_fails_the_config_check(tmp_path):
    problems = check_demo.check_config(_storefront(tmp_path, kind="association"))
    assert len(problems) == 1
    assert "relation_kind" in problems[0]
    assert "association" in problems[0]


def test_the_storefront_config_on_main_passes_the_config_check(tmp_path):
    assert check_demo.check_config(_storefront(tmp_path)) == []


def test_region_addresses_given_only_to_a_regions_node_do_not_fail_the_check(tmp_path, monkeypatch):
    """retail reads its region stores at ${env:PROVISA_DEMO_EU_PG_URL}, ${env:PROVISA_DEMO_US_PG_URL}
    and ${env:REDIS_URL}, which only a regions node is given: the check is of the model, so the
    unset addresses are not a refusal."""
    for name in ("PROVISA_DEMO_EU_PG_URL", "PROVISA_DEMO_US_PG_URL", "REDIS_URL"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "retail"
    shutil.copytree(_REPO / "demo" / "named" / "retail", home)
    assert check_demo.check_config(home) == []


class _Registry:
    """Stands in for the registry: records each version pushed and whether as the latest too."""

    pushed: list[tuple[str, bool]] = []

    def __init__(self, url: str, credentials: tuple[str, str] | None = None) -> None:
        self.url = url

    def push(self, manifest: bundles.BundleManifest, bundle: bytes, *, latest: bool) -> str:
        _Registry.pushed.append((manifest.version, latest))
        return "sha256:0"


def _push(tmp_path: Path, home: Path, monkeypatch) -> tuple[Path, bundles.BundleManifest]:
    monkeypatch.setenv("PROVISA_DEMO_REGISTRY_USER", "ci")
    monkeypatch.setenv("PROVISA_DEMO_REGISTRY_TOKEN", "token")
    monkeypatch.setattr(bundles, "Registry", _Registry)
    _Registry.pushed = []
    manifest = bundles.BundleManifest("storefront", "202612051200-abcdef012", "abcdef012", "0.1.0")
    path = tmp_path / f"storefront-{manifest.version}.tar.gz"
    path.write_bytes(bundles.pack(home, manifest))
    return path, manifest


def test_push_refuses_a_bundle_whose_config_this_provisa_refuses(tmp_path, monkeypatch):
    path, manifest = _push(tmp_path, _storefront(tmp_path, kind="association"), monkeypatch)
    with pytest.raises(bundles.BundleError, match="relation_kind") as refused:
        demo_bundle.push(
            demo_bundle.argparse.Namespace(bundle=path, registry="https://r", version_only=False)
        )
    assert f"demo storefront {manifest.version} is not published" in str(refused.value)
    assert _Registry.pushed == []


def test_push_publishes_a_bundle_whose_config_parses(tmp_path, monkeypatch):
    path, manifest = _push(tmp_path, _storefront(tmp_path), monkeypatch)
    assert demo_bundle.main(["push", str(path), "--registry", "https://r"]) == 0
    assert demo_bundle.main(["push", str(path), "--registry", "https://r", "--version-only"]) == 0
    assert _Registry.pushed == [(manifest.version, True), (manifest.version, False)]
