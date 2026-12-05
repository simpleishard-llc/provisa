# Copyright (c) 2026 Kenneth Stott
# Canary: 32181a8a-2e21-4195-8e37-6e0194c67e7b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A server runs only the demo bundles built for the code it runs (REQ-2006, amended 2026-12-05).

cloud.provisa.dev lost its profiling and streaming demos on 2026-12-04: the node's sync pulled each
demo's latest bundle, built from main (RelationKind related/lookup), under older code. Now the
build carries the version of each demo it pins (demo-bundle-pins.yaml, stamped by
``scripts/demo_bundle.py pin`` for the commit deployed: the newest bundle built from it or a commit
before it); the pull reads that pin, the tier asks the node only for it, the sync refuses a demo the
build pins none of by name and keeps its last good version, and deploy-cloud ships the pin inside
the tree it pushes."""

# Requirements: REQ-2006, REQ-2049

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from provisa.core import demo_bundles as db
from tests.unit import test_demo_bundles as round_trip

pytestmark = pytest.mark.unit

_PUBLISHER = round_trip._PUBLISHER
_demo = round_trip._demo
#: The in-memory OCI registry the bundle round trip tests use.
registry_pair = round_trip.registry_pair

_REPO = Path(__file__).resolve().parents[2]
_OLD = "202612030900-1a2b3c4d5"
_NEW = "202612041200-5e6f7a8b9"


def _script():
    spec = importlib.util.spec_from_file_location(
        "demo_bundle_script", _REPO / "scripts" / "demo_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _publish(make, tmp_path, version: str) -> None:
    manifest = db.BundleManifest("weblogs", version, version.split("-")[1], "0.1.0a483")
    make(_PUBLISHER).push(manifest, db.pack(_demo(tmp_path / version), manifest))


@pytest.fixture
def pins(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "pins.yaml"
    monkeypatch.setenv(db.PINS_ENV, str(path))
    return path


# --- the pull fetches the pinned version, never a newer one -------------------------------------


def _pull_into(make, monkeypatch, spec: str, into: Path) -> Path:
    # pull_into builds its own Registry: it is handed the fake's.
    registry = make()
    monkeypatch.setattr(db, "Registry", lambda _url: registry)
    return db.pull_into(spec, into, "https://reg.test/acme")


def test_a_pull_naming_no_version_fetches_the_pinned_one_not_a_newer_one(
    tmp_path, registry_pair, pins, monkeypatch
):
    _fake, make = registry_pair
    monkeypatch.setattr(db, "running_provisa", lambda: "0.1.0a483")
    _publish(make, tmp_path, _OLD)
    _publish(make, tmp_path, _NEW)  # built from newer code, published since
    db.write_pins(pins, {"weblogs": _OLD})
    pulled = _pull_into(make, monkeypatch, "weblogs", tmp_path / "demos")
    assert pulled == tmp_path / "demos" / "weblogs" / _OLD
    assert json.loads((pulled / db.MANIFEST_FILE).read_text())["version"] == _OLD
    assert sorted(p.name for p in (tmp_path / "demos" / "weblogs").iterdir()) == [_OLD]


def test_a_demo_the_build_pins_none_of_is_refused_by_name_and_nothing_pulled(
    tmp_path, registry_pair, pins, monkeypatch
):
    _fake, make = registry_pair
    _publish(make, tmp_path, _NEW)
    db.write_pins(pins, {"sonnets": _OLD})
    with pytest.raises(db.BundleError, match=r"demo weblogs: this build pins no bundle of it"):
        _pull_into(make, monkeypatch, "weblogs", tmp_path / "demos")
    assert not (tmp_path / "demos" / "weblogs").exists()


def test_a_build_carrying_no_pins_file_is_refused_by_name(tmp_path, pins):
    with pytest.raises(db.BundleError, match=f"this build pins no demo bundles: {pins} is missing"):
        db.pinned_version("weblogs")


def test_the_build_s_own_pins_file_is_read_when_no_other_is_named(monkeypatch):
    monkeypatch.delenv(db.PINS_ENV, raising=False)
    assert db.pins_file() == _REPO / "provisa" / "_config" / "demo-bundle-pins.yaml"


@pytest.mark.parametrize("text", ["- weblogs\n", "weblogs: latest\n", "weblogs: 7\n"])
def test_a_malformed_pins_file_is_refused(pins, text):
    pins.write_text(text)
    with pytest.raises(db.BundleError):
        db.pinned_version("weblogs")


def test_a_bundle_is_published_under_its_version_alone(tmp_path, registry_pair):
    fake, make = registry_pair
    _publish(make, tmp_path, _OLD)
    assert set(fake.manifests) == {f"weblogs-{_OLD}"}


def test_the_published_versions_of_a_demo_are_listed_across_pages(registry_pair):
    fake, make = registry_pair
    pages = {
        None: (["weblogs-" + _OLD, "weblogsx-" + _NEW, "weblogs-latest"], "weblogs-" + _OLD),
        "weblogs-" + _OLD: (["weblogs-" + _NEW, "sonnets-" + _OLD], None),
    }
    handler = fake.handler

    def tags(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/tags/list"):
            return handler(request)
        if not request.headers.get("authorization", "").startswith("Bearer t:"):
            return handler(request)  # the challenge
        listed, last = pages[request.url.params.get("last")]
        headers = {}
        if last is not None:
            headers["link"] = f'</v2/acme/provisa-demos/tags/list?n=1000&last={last}>; rel="next"'
        return httpx.Response(200, json={"tags": listed}, headers=headers)

    fake.handler = tags
    assert make().versions("weblogs") == [_OLD, _NEW]


# --- the pin a commit's build carries ------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def history(tmp_path, monkeypatch):
    """A checkout of three commits, A then B then C, as the pin step sees it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    shas = []
    for name in ("a", "b", "c"):
        (repo / name).write_text(name)
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", name)
        shas.append(_git(repo, "rev-parse", "HEAD"))
    script = _script()
    monkeypatch.setattr(script, "_REPO", repo)
    return script, shas


class _Versions:
    def __init__(self, versions: dict[str, list[str]]) -> None:
        self._versions = versions

    def versions(self, name: str) -> list[str]:
        return sorted(self._versions.get(name, []))


def test_a_build_pins_the_newest_bundle_built_from_its_commit_or_before(history, capsys):
    script, (a, b, c) = history
    registry = _Versions(
        {
            "weblogs": [f"202612010000-{a[:9]}", f"202612020000-{b[:9]}", f"202612030000-{c[:9]}"],
            # Built on a branch never merged here: not in this history, never pinned.
            "sonnets": [f"202612010000-{a[:9]}", "202612090000-0123456789"],
            "profiling": [f"202612030000-{c[:9]}"],  # built only after the commit deployed
        }
    )
    pins = script.pins_for(["weblogs", "sonnets", "profiling"], b, registry)
    assert pins == {"weblogs": f"202612020000-{b[:9]}", "sonnets": f"202612010000-{a[:9]}"}
    assert (
        f"demo profiling: no bundle built at or before {b}; not pinned" in capsys.readouterr().err
    )


def test_a_shallow_checkout_cannot_pin(history, monkeypatch):
    script, (_a, b, _c) = history
    real = script._git

    def shallow(*args):
        if args == ("rev-parse", "--is-shallow-repository"):
            return SimpleNamespace(returncode=0, stdout="true\n", stderr="")
        return real(*args)

    monkeypatch.setattr(script, "_git", shallow)
    with pytest.raises(db.BundleError, match="shallow clone"):
        script.pins_for(["weblogs"], b, _Versions({}))


def test_the_pin_command_writes_the_pins_file_the_pull_reads(history, tmp_path, monkeypatch):
    script, (a, _b, c) = history
    monkeypatch.setattr(
        db, "Registry", lambda _url: _Versions({"weblogs": [f"202612010000-{a[:9]}"]})
    )
    out = tmp_path / "built" / "demo-bundle-pins.yaml"
    assert script.main(["pin", "weblogs", "--commit", c, "--out", str(out)]) == 0
    assert db.read_pins(out) == {"weblogs": f"202612010000-{a[:9]}"}


# --- the tier asks the node only for the pinned version ------------------------------------------


def _follow(monkeypatch, *, pinned, ready: str) -> list[str]:
    from provisa.api import demo_templates

    asked: list[str] = []

    def _pinned(_name):
        if isinstance(pinned, Exception):
            raise pinned
        return pinned

    monkeypatch.setattr(demo_templates, "_following", {})
    monkeypatch.setattr(demo_templates, "bundled_demos", lambda: ("weblogs",))
    monkeypatch.setattr(db, "pinned_version", _pinned)
    monkeypatch.setattr(db, "ready_version", lambda _name: ready)
    monkeypatch.setattr(db, "request", asked.append)
    monkeypatch.setattr(db, "hold", lambda _name: None)
    monkeypatch.setattr("provisa.api.admin.orgs_router._admin_pool", lambda: object())
    monkeypatch.setattr(
        demo_templates,
        "template_builds",
        SimpleNamespace(state_of=lambda _name: "queued", waits=lambda _name: False),
    )
    asyncio.run(demo_templates.follow_pin("weblogs"))
    return asked


def test_the_tier_asks_for_the_pinned_version_when_it_is_not_the_ready_one(monkeypatch):
    assert _follow(monkeypatch, pinned=_NEW, ready=_OLD) == ["weblogs"]


def test_the_tier_asks_for_nothing_while_the_ready_version_is_the_pinned_one(monkeypatch):
    # No registry is asked at all: a newer version published since changes nothing.
    monkeypatch.delenv("PROVISA_DEMO_REGISTRY", raising=False)
    assert _follow(monkeypatch, pinned=_OLD, ready=_OLD) == []


def test_a_build_pinning_no_bundle_asks_for_none_and_says_so_by_name(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    refused = db.BundleError("demo weblogs: this build pins no bundle of it (pins.yaml)")
    assert _follow(monkeypatch, pinned=refused, ready=_OLD) == []
    assert "demo weblogs: this build pins no bundle of it" in caplog.text


# --- the node's sync ------------------------------------------------------------------------------


def _sync(tmp_path, *, pull: str, prepare=None):
    bundles = tmp_path / "bundles"
    (bundles / "weblogs").mkdir(parents=True)
    if prepare is not None:
        prepare(bundles / "weblogs")
    calls = tmp_path / "calls"
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "pull").write_text(f'#!/usr/bin/env bash\necho "$*" >> {tmp_path / "pulls"}\n{pull}')
    (fake / "pull").chmod(0o755)
    (fake / "demo_stores.py").write_text(
        f"import sys\nopen({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
    )
    env = {
        **os.environ,
        "PROVISA_DEMO_BUNDLES": "weblogs",
        "DEMO_BUNDLES_DIR": str(bundles),
        "DEMO_PULL": str(fake / "pull"),
        "DEMO_PULL_INTO": str(bundles),
        "DEMO_STORES": str(fake / "demo_stores.py"),
        "DEMO_STORES_SHARED": "/shared.yml",
        "DEMO_STORES_PROJECT": "provisa-demo-stores",
        "DEMO_STORES_KAFKA_PORT": "29092",
    }
    run = subprocess.run(
        ["bash", str(_REPO / "scripts" / "demo_stores_sync.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    pulls = (tmp_path / "pulls").read_text().splitlines()
    asked = calls.read_text().splitlines() if calls.exists() else []
    return run, bundles / "weblogs", pulls, asked


def test_the_sync_asks_for_the_demo_by_name_alone_and_offers_the_pinned_version(tmp_path):
    bundles = tmp_path / "bundles"
    run, demo, pulls, _asked = _sync(
        tmp_path, pull=f"mkdir -p {bundles}/weblogs/{_OLD}\necho {bundles}/weblogs/{_OLD}\n"
    )
    assert run.returncode == 0, run.stderr
    # Never <name>@<version> or a latest: the pull reads the pin its build carries.
    assert pulls == [f"pull weblogs --into {bundles}"]
    assert (demo / "pulled").read_text().strip() == _OLD


def test_a_demo_the_build_pins_none_of_keeps_its_last_good_version_and_is_named(tmp_path):
    def last_good(demo: Path) -> None:
        (demo / _OLD).mkdir()
        (demo / _OLD / "stores.env").write_text("PG=1\n")
        (demo / "pulled").write_text(_OLD + "\n")
        (demo / "ready").write_text(_OLD + "\n")
        (demo / "requested").write_text("requested\n")

    run, demo, _pulls, asked = _sync(
        tmp_path,
        pull="echo 'ERROR: demo weblogs: this build pins no bundle of it (pins.yaml)' >&2\nexit 2\n",
        prepare=last_good,
    )
    assert run.returncode != 0
    assert "demo weblogs: this build pins no bundle of it" in run.stderr
    assert f"demo weblogs: its pinned bundle could not be pulled; keeping {_OLD}" in run.stderr
    assert (demo / "pulled").read_text().strip() == _OLD
    assert (demo / "ready").read_text().strip() == _OLD
    assert (demo / _OLD / "stores.env").is_file()
    assert asked == []  # nothing taken down, nothing brought up


def test_a_version_newer_than_the_pinned_one_is_taken_down_once_the_pinned_one_is_ready(tmp_path):
    """Code rolled back: its pin is older than the version the node ran, which no build pins."""

    def ran_newer(demo: Path) -> None:
        (demo / _NEW).mkdir()
        (demo / _NEW / "stores.env").write_text("PG=1\n")
        (demo / "pulled").write_text(_NEW + "\n")
        (demo / "requested").write_text("requested\n")

    bundles = tmp_path / "bundles"
    run, demo, _pulls, asked = _sync(
        tmp_path,
        pull=f"mkdir -p {bundles}/weblogs/{_OLD}\necho {bundles}/weblogs/{_OLD}\n",
        prepare=ran_newer,
    )
    assert run.returncode == 0, run.stderr
    assert (demo / "ready").read_text().strip() == _OLD
    assert f"drop weblogs {_NEW}" in asked
    assert not (demo / _NEW).exists()


# --- deploy-cloud ships the pin with the code ----------------------------------------------------


def _function(text: str, name: str) -> str:
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


def _fake_checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "provisa" / "_config").mkdir(parents=True)
    (repo / "provisa" / "__init__.py").write_text("")
    # A pins file an earlier stamp left in the checkout: never the one shipped.
    (repo / "provisa" / "_config" / "demo-bundle-pins.yaml").write_text("weblogs: stale\n")
    (repo / "vendor" / "buenavista" / "buenavista").mkdir(parents=True)
    (repo / "vendor" / "buenavista" / "buenavista" / "__init__.py").write_text("")
    lists = repo / "packaging" / "linux" / "demo-stores"
    lists.mkdir(parents=True)
    (lists / "sandbox-tier-bundles").write_text("weblogs,drafty\n")
    (lists / "regions-tier-bundles").write_text("retail\n")
    for name, published in (("weblogs", True), ("drafty", False), ("retail", True)):
        (repo / "demo" / "named" / name).mkdir(parents=True)
        (repo / "demo" / "named" / name / "demo.yaml").write_text(
            f"published: {'true' if published else 'false'}\n"
        )
    (repo / ".venv" / "bin").mkdir(parents=True)
    python = repo / ".venv" / "bin" / "python"
    python.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" > {tmp_path / "stamped"}\n'
        'while [ $# -gt 0 ]; do [ "$1" = --out ] && out="$2"; shift; done\n'
        f'printf "weblogs: {_OLD}\\nretail: {_NEW}\\n" > "$out"\n'
    )
    python.chmod(0o755)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "provisa/__init__.py")
    _git(repo, "commit", "-q", "-m", "code")
    return repo


def test_deploy_cloud_stamps_the_pin_for_the_commit_and_ships_it_inside_the_tree(tmp_path):
    text = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    build_api = _function(text, "build_api")
    assert "stamp_demo_pins\n  pack_api\n" in build_api
    repo = _fake_checkout(tmp_path)
    stage = tmp_path / "stage"
    tree = stage / "encoders" / "tree" / "provisa"
    tree.mkdir(parents=True)
    for arch in ("x86_64", "aarch64"):
        (tree / f"_encoders.cpython-312-{arch}-linux-gnu.so").write_text(arch)
    pins_line = next(line for line in text.splitlines() if line.startswith("DEMO_PINS="))
    body = "\n".join(
        [
            "set -euo pipefail",
            f"REPO={repo}",
            f"STAGE={stage}",
            pins_line,
            _function(text, "demo_stores_bundles"),
            _function(text, "stamp_demo_pins"),
            _function(text, "pack_api"),
            "stamp_demo_pins",
            "pack_api",
        ]
    )
    done = subprocess.run(["bash", "-c", body], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    head = _git(repo, "rev-parse", "HEAD")
    stamped = (tmp_path / "stamped").read_text().split()
    assert stamped[:3] == [f"{repo}/scripts/demo_bundle.py", "pin", "weblogs,retail"]
    assert stamped[3:5] == ["--commit", head]
    with tarfile.open(stage / "api.tgz") as tar:
        members = [m.name for m in tar.getmembers()]
        assert members.count("provisa/_config/demo-bundle-pins.yaml") == 1
        shipped = tar.extractfile("provisa/_config/demo-bundle-pins.yaml")
        assert shipped is not None
        assert shipped.read().decode() == f"weblogs: {_OLD}\nretail: {_NEW}\n"
        assert "provisa/_encoders.cpython-312-x86_64-linux-gnu.so" in members
        assert "buenavista/__init__.py" in members
