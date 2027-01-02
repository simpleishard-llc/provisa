# Copyright (c) 2026 Kenneth Stott
# Canary: 4c8b94cf-8e93-452b-8162-9d8c097906e8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-12-05, THE DEMO TIER IS A CONTAINER IMAGE): the sandbox and regions tiers
run a demo image, the app image with one build's demo bundles baked in.

scripts/demo_image.py stages, for each published demo the tiers offer, the newest bundle built from
the image's commit or an ancestor of it -- never a later build, never one off its history -- and
docker/demo.Dockerfile verifies every staged bundle inside the image
(provisa.core.demo_image verify): a bundle the image's code cannot serve fails the image build,
never a running server. CI builds the image from the app image on every push to main."""

# Requirements: REQ-2006, REQ-1920

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
import yaml

from provisa.core import demo_bundles as bundles
from provisa.core import demo_image

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_NAMED = _REPO / "demo" / "named"
_COMMIT = "1" * 40


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, _REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stager = _script("demo_image")


def _bake(root: Path, name: str, version: str, *, fmt: int = bundles.DEMO_FORMAT) -> Path:
    """Demo ``name``'s checkout directory staged as its bundle ``version`` under ``root``."""
    home = root / name / version
    shutil.copytree(_NAMED / name, home)
    manifest = bundles.BundleManifest(name, version, _COMMIT, "0.1.0a497", fmt)
    (home / bundles.MANIFEST_FILE).write_text(json.dumps(manifest.__dict__))
    return home


def _staged(tmp_path: Path, **demos: str) -> Path:
    root = tmp_path / "demo-image"
    root.mkdir()
    for name, version in demos.items():
        _bake(root, name, version)
    demo_image.StagedDemos(_COMMIT, dict(demos)).write(root)
    return root


def test_staged_bundles_this_provisa_serves_verify(tmp_path):
    root = _staged(tmp_path, storefront="202612060132-fc5ee8fc5", starthere="202612032123-87c400a")
    assert demo_image.verify(root) == []
    assert demo_image._main(["verify", str(root)]) == 0


def test_a_bundle_whose_config_this_provisa_refuses_fails_the_image_build(tmp_path, capsys):
    """cloud-dev, 2026-12-05: storefront's bundle still declared relation_kind association, a kind
    REQ-2371 retired, and failed only at a visitor's open. Baked into an image it fails the build:
    the Dockerfile's verify step exits non-zero, naming the demo."""
    root = _staged(tmp_path, storefront="202612060132-fc5ee8fc5")
    config = root / "storefront" / "202612060132-fc5ee8fc5" / "config.yaml"
    text = config.read_text()
    assert "relation_kind: related" in text
    config.write_text(text.replace("relation_kind: related", "relation_kind: association"))

    problems = demo_image.verify(root)
    assert len(problems) == 1 and problems[0].startswith("storefront: ")
    assert "association" in problems[0]
    assert demo_image._main(["verify", str(root)]) == 1
    assert "storefront" in capsys.readouterr().err


def test_a_bundle_in_another_demo_format_fails_the_image_build(tmp_path):
    root = tmp_path / "demo-image"
    root.mkdir()
    _bake(root, "starthere", "202612032123-87c400a", fmt=bundles.DEMO_FORMAT - 1)
    demo_image.StagedDemos(_COMMIT, {"starthere": "202612032123-87c400a"}).write(root)
    (problem,) = demo_image.verify(root)
    assert problem.startswith("starthere: ") and "demo format" in problem


def test_what_is_staged_must_be_what_the_record_names(tmp_path):
    root = _staged(tmp_path, starthere="202612032123-87c400a")
    _bake(root, "files", "202612032123-87c400a")  # staged, never recorded
    _bake(root, "starthere", "202612010000-87c400a")  # a second version beside the recorded one
    record = json.loads((root / demo_image.RECORD).read_text())
    record["demos"]["quality"] = "202612032123-87c400a"  # recorded, never staged
    (root / demo_image.RECORD).write_text(json.dumps(record))

    problems = demo_image.verify(root)
    assert any(p.startswith("files: staged but not in") for p in problems)
    assert any(p.startswith("quality: ") and "not staged" in p for p in problems)
    assert any(p.startswith("starthere: other versions staged") for p in problems)


def test_a_directory_with_no_record_is_no_demo_image(tmp_path):
    with pytest.raises(demo_image.DemoImageError, match="demo-image.json"):
        demo_image.verify(tmp_path)
    assert demo_image._main(["verify", str(tmp_path)]) == 2


# -- staging: the bundles built for the image's commit -------------------------------------------


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


@pytest.fixture
def history(tmp_path, monkeypatch):
    """A repository of three commits on main and one on a branch never merged; the stager reads
    its history."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.invalid")
    _git(repo, "config", "user.name", "ci")
    commits = []
    for n in range(3):
        (repo / "f").write_text(str(n))
        _git(repo, "add", "f")
        _git(repo, "commit", "-q", "-m", f"c{n}")
        commits.append(_git(repo, "rev-parse", "HEAD"))
    _git(repo, "checkout", "-q", "-b", "side", commits[0])
    (repo / "g").write_text("side")
    _git(repo, "add", "g")
    _git(repo, "commit", "-q", "-m", "side")
    side = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    monkeypatch.setattr(stager, "_REPO", repo)
    return commits, side


class _Registry:
    """Stands in for the registry: the versions published of each demo, and what was pulled."""

    def __init__(self, published: dict[str, list[str]]) -> None:
        self.published = published
        self.pulled: list[tuple[str, str]] = []

    def versions(self, name: str) -> list[str]:
        return sorted(self.published.get(name, []))

    def pull(self, name: str, tag: str, target: Path, running: str) -> None:
        self.pulled.append((name, tag))
        target.mkdir()
        (target / "config.yaml").write_text("sources: []\n")


def _v(minute: str, commit: str) -> str:
    return f"2026120{minute}-{commit[:9]}"


def test_the_newest_bundle_built_at_or_before_the_commit_is_staged(history, tmp_path):
    (c0, c1, c2), side = history
    registry = _Registry(
        {
            # c2 is the image's commit's child: a later build is never staged with older code.
            "weblogs": [_v("10000", c0), _v("20000", c1), _v("30000", c2)],
            # built from a branch never merged, later than every main build: never staged.
            "reviews": [_v("10000", c0), _v("40000", side)],
        }
    )
    out = tmp_path / "out"
    staged = stager.stage(["weblogs", "reviews"], c1, out, registry)

    assert staged.demos == {"weblogs": _v("20000", c1), "reviews": _v("10000", c0)}
    assert registry.pulled == [("weblogs", _v("20000", c1)), ("reviews", _v("10000", c0))]
    assert demo_image.StagedDemos.read(out) == staged
    assert staged.commit == c1


def test_a_published_demo_with_no_bundle_for_the_commit_fails_the_staging(history, tmp_path):
    (c0, c1, _c2), _side = history
    registry = _Registry({"weblogs": [_v("10000", c0)], "reviews": [_v("30000", _c2)]})
    with pytest.raises(stager.StageError, match="reviews"):
        stager.stage(["weblogs", "reviews"], c1, tmp_path / "out", registry)
    assert not (tmp_path / "out").exists()


@pytest.fixture
def changed_demo(history):
    """``weblogs`` changed under demo/named after the commit its bundle was built from, and a
    later commit that changes nothing of it."""
    (_c0, _c1, built), _side = history
    repo = stager._REPO
    changed = repo / "demo" / "named" / "weblogs"
    changed.mkdir(parents=True)
    (changed / "demo.yaml").write_text("published: true\n")
    _git(repo, "add", "demo")
    _git(repo, "commit", "-q", "-m", "weblogs changed")
    change = _git(repo, "rev-parse", "HEAD")
    (repo / "f").write_text("later")
    _git(repo, "commit", "-q", "-a", "-m", "elsewhere")
    return built, change, _git(repo, "rev-parse", "HEAD")


def test_a_release_build_refuses_a_bundle_older_than_its_demos_last_change(
    changed_demo, tmp_path, monkeypatch, capsys
):
    """No demo bundle was published from 11 to 14 December 2026, and every image staged the older
    ones saying nothing. A release build names them and stops; main's names them and goes on."""
    built, change, head = changed_demo
    registry = _Registry({"weblogs": [_v("10000", built)], "reviews": [_v("10000", built)]})
    monkeypatch.setattr(stager, "offered_demos", lambda: ["weblogs", "reviews"])
    monkeypatch.setattr(stager.bundles, "Registry", lambda _url: registry)

    release = ["stage", "--release", "--commit", head, "--out", str(tmp_path / "release")]
    assert stager.main(release) == 2
    refused = capsys.readouterr().err
    assert f"weblogs {_v('10000', built)}" in refused and change[:9] in refused
    assert "reviews" not in refused  # nothing of it changed since its bundle
    assert not (tmp_path / "release").exists()

    assert stager.main(["stage", "--commit", head, "--out", str(tmp_path / "main")]) == 0
    printed = capsys.readouterr().err
    assert f"weblogs {_v('10000', built)}" in printed and change[:9] in printed
    assert "reviews" not in printed


def test_a_release_build_stages_a_bundle_built_at_or_after_its_demos_last_change(
    changed_demo, tmp_path, capsys
):
    _built, change, head = changed_demo
    registry = _Registry({"weblogs": [_v("10000", change)]})
    staged = stager.stage(["weblogs"], head, tmp_path / "out", registry, release=True)
    assert staged.demos == {"weblogs": _v("10000", change)}
    assert capsys.readouterr().err == ""


def test_a_bundle_of_the_demo_as_it_is_is_staged_over_a_later_one_of_an_older_release(
    changed_demo, tmp_path
):
    """Release 524 published its own provisioning, without main's change to it, minutes after main
    published the changed one, and was then merged into 525: the later bundle was taken and the
    release build refused it, with the right one published (run 53218546338)."""
    built, change, _head = changed_demo
    repo = stager._REPO
    _git(repo, "checkout", "-q", "-b", "older-release", built)
    (repo / "h").write_text("a fix on the older release")
    _git(repo, "add", "h")
    _git(repo, "commit", "-q", "-m", "older release")
    older = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-edit", "older-release")
    head = _git(repo, "rev-parse", "HEAD")
    registry = _Registry({"weblogs": [_v("10000", change), _v("20000", older)]})

    staged = stager.stage(["weblogs"], head, tmp_path / "out", registry, release=True)
    assert staged.demos == {"weblogs": _v("10000", change)}
    named = repo / "demo" / "named"
    assert stager.stale_demos(head, registry, named) == []

    # With only the older release's bundle the demo is stale, and a release still refuses it.
    registry = _Registry({"weblogs": [_v("20000", older)]})
    assert stager.stale_demos(head, registry, named) == ["weblogs"]
    with pytest.raises(stager.StageError, match="weblogs"):
        stager.stage(["weblogs"], head, tmp_path / "refused", registry, release=True)


def test_the_demos_to_build_are_the_published_ones_older_than_their_last_change(
    changed_demo, monkeypatch, capsys
):
    """The run that was to build 28 demos on 25 December 2026 was cancelled, no later one built
    them, and the nightly's packaging refused them all (run 51781719799)."""
    built, change, head = changed_demo
    named = stager._REPO / "demo" / "named"
    for name, published in (("reviews", "true"), ("banking", "false"), ("files", "true")):
        (named / name).mkdir()
        (named / name / "demo.yaml").write_text(f"published: {published}\n")
    _git(stager._REPO, "add", "demo")
    _git(stager._REPO, "commit", "-q", "-m", "more demos")
    head = _git(stager._REPO, "rev-parse", "HEAD")
    published = {
        "weblogs": [_v("10000", built)],  # older than its change
        "reviews": [_v("20000", head)],  # built with it
        # files was never built; banking is not published
    }
    registry = _Registry(published)
    monkeypatch.setattr(stager, "_NAMED", named)
    assert stager.stale_demos(head, registry, named) == ["files", "weblogs"]
    said = capsys.readouterr().err
    assert "demo files: no bundle" in said
    assert f"demo weblogs: {_v('10000', built)}" in said and change[:9] in said

    published["weblogs"].append(_v("20000", change))
    published["files"] = [_v("20000", head)]
    assert stager.stale_demos(head, registry, named) == []


def _bundles_workflow() -> dict:
    return yaml.safe_load((_REPO / ".github" / "workflows" / "demo-bundles.yml").read_text())


@pytest.mark.parametrize(
    ("event", "built"),
    [("push", ["reviews", "weblogs"]), ("schedule", ["weblogs"])],
)
def test_a_push_or_a_night_builds_the_stale_demos_beside_those_the_push_changed(
    event, built, changed_demo, tmp_path
):
    """The plan step itself, run on a push that changed ``reviews`` while ``weblogs`` is stale."""
    _built, _change, before = changed_demo
    repo = stager._REPO
    (repo / "demo" / "named" / "reviews").mkdir()
    (repo / "demo" / "named" / "reviews" / "demo.yaml").write_text("published: true\n")
    _git(repo, "add", "demo")
    _git(repo, "commit", "-q", "-m", "reviews")
    (plan,) = [s for s in _bundles_workflow()["jobs"]["plan"]["steps"] if s.get("id") == "plan"]
    tools = tmp_path / "bin"
    tools.mkdir()
    asked = tmp_path / "asked"
    (tools / "uv").write_text(f'#!/bin/bash\necho "$@" > {asked}\necho weblogs\n')
    (tools / "uv").chmod(0o755)
    out = tmp_path / "output"
    head = _git(repo, "rev-parse", "HEAD")
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", plan["run"]],
        cwd=repo,
        check=True,
        env={
            **os.environ,
            "PATH": f"{tools}:{os.environ['PATH']}",
            "EVENT": event,
            "NAMED": "",
            "BEFORE": before if event == "push" else "",
            "GITHUB_SHA": head,
            "GITHUB_OUTPUT": str(out),
        },
    )
    assert json.loads(out.read_text().removeprefix("demos=")) == built
    assert asked.read_text().split()[-4:] == ["scripts/demo_image.py", "stale", "--commit", head]


def test_stale_bundles_are_built_every_night_before_the_nightly_pins_its_commit():
    def hour(name: str) -> int:
        workflow = yaml.safe_load((_REPO / ".github" / "workflows" / name).read_text())
        (entry,) = workflow[True]["schedule"]
        return int(entry["cron"].split()[1])

    # A bundle job may run 150 minutes.
    assert hour("nightly-main.yml") - hour("demo-bundles.yml") >= 3


def test_no_bundle_run_cancels_another():
    concurrency = _bundles_workflow()["concurrency"]
    assert concurrency["cancel-in-progress"] is False
    assert "github.run_id" in concurrency["group"]  # each dispatch is a group of its own


def test_only_the_release_build_stages_as_a_release():
    stages = {}
    for name in ("release-prebuilt.yml", "docker-image.yml"):
        workflow = yaml.safe_load((_REPO / ".github" / "workflows" / name).read_text())
        (stages[name],) = [
            run
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])  # a job that calls a workflow has none
            if "scripts/demo_image.py stage" in (run := str(step.get("run", "")))
        ]
    assert "--release" in stages["release-prebuilt.yml"].split()
    assert "--release" not in stages["docker-image.yml"].split()


class _CarryingRegistry(_Registry):
    """A registry whose bundles are a demo's checkout directory with a seed of built views."""

    def __init__(self, published: dict[str, list[str]], seed: dict[str, dict]) -> None:
        super().__init__(published)
        self.seed = seed

    def pull(self, name: str, tag: str, target: Path, running: str) -> None:
        shutil.copytree(_NAMED / name, target)
        for path, record in self.seed.items():
            (target / "seeded" / path).parent.mkdir(parents=True, exist_ok=True)
            (target / "seeded" / path).write_text(json.dumps(record))


_EU_VIEWS = ("eu_customers_pseudonymised", "eu_mail_review", "eu_marketing_audience")


@pytest.mark.parametrize(
    ("name", "old", "now"),
    [
        (
            "reproduce",
            {"views.json": {"tables": ["mv_view_exposure"]}},
            {"views.json": {"tables": ["mv_views__view_exposure"]}},
        ),
        (
            "retail",
            {
                "regions/eu/record.json": {
                    "views": [f"mv_view_{v}" for v in _EU_VIEWS],
                    "builds": [],
                }
            },
            {
                "regions/eu/record.json": {
                    "views": [f"mv_views__view_{v}" for v in _EU_VIEWS],
                    "builds": [],
                },
                "regions/us/record.json": {"views": [], "builds": []},
            },
        ),
    ],
)
def test_a_bundle_whose_views_are_stored_under_other_names_is_not_staged(
    history, tmp_path, name, old, now
):
    """REQ-1162, REQ-2068: what a bundle carries of its views is found by their stored tables'
    names. reproduce's, provisioning's and retail's published bundles kept the names of before a
    view was stored by its schema and name: their history was not found, and nothing said so."""
    (_c0, c1, _c2), _side = history
    published = {name: [_v("10000", c1)]}
    with pytest.raises(stager.StageError, match=f"{name} .*must|must.*{name} "):
        stager.stage([name], c1, tmp_path / "old", _CarryingRegistry(published, old))
    staged = stager.stage([name], c1, tmp_path / "now", _CarryingRegistry(published, now))
    assert staged.demos == {name: _v("10000", c1)}


def test_a_bundle_whose_region_builds_have_no_completion_time_is_not_staged(history, tmp_path):
    """REQ-1920: each region seed's view builds name when they completed, which a read of the view
    from another region names. Retail's bundle 202612171410-43df6de53, built before the record held
    that time, was staged and every demo image read of its eu views refused (release 519)."""
    (_c0, c1, _c2), _side = history
    views = [f"mv_views__view_{v}" for v in _EU_VIEWS]
    at = "2026-12-17 14:12:05+00:00"

    def seed(**times: str) -> dict:
        builds = [{"mv_id": f"view-views.view_{v}", "region": "eu", **times} for v in _EU_VIEWS]
        return {
            "regions/eu/record.json": {"views": views, "builds": builds},
            "regions/us/record.json": {"views": [], "builds": []},
        }

    published = {"retail": [_v("10000", c1)]}
    with pytest.raises(
        stager.StageError, match=r"retail .*no completion time: .*view_eu_mail_review"
    ):
        stager.stage(
            ["retail"], c1, tmp_path / "old", _CarryingRegistry(published, seed(last_refresh_at=at))
        )
    staged = stager.stage(
        ["retail"],
        c1,
        tmp_path / "now",
        _CarryingRegistry(published, seed(last_refresh_at=at, built_at=at)),
    )
    assert staged.demos == {"retail": _v("10000", c1)}


def test_a_shallow_clone_cannot_stage(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "user.email", "ci@example.invalid")
    _git(origin, "config", "user.name", "ci")
    for n in range(2):
        (origin / "f").write_text(str(n))
        _git(origin, "add", "f")
        _git(origin, "commit", "-q", "-m", f"c{n}")
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{origin}", str(shallow)], check=True
    )
    monkeypatch.setattr(stager, "_REPO", shallow)
    with pytest.raises(stager.StageError, match="shallow"):
        stager.versions_for(["weblogs"], _git(shallow, "rev-parse", "HEAD"), _Registry({}))


def test_the_tiers_published_demos_are_staged_and_an_unpublished_one_is_named(tmp_path, capsys):
    named = tmp_path / "named"
    for name, published in (("alpha", True), ("beta", False), ("gamma", True)):
        (named / name).mkdir(parents=True)
        (named / name / "demo.yaml").write_text(yaml.safe_dump({"published": published}))
    sandbox = tmp_path / "sandbox-tier-bundles"
    regions = tmp_path / "regions-tier-bundles"
    sandbox.write_text("alpha,beta\n")
    regions.write_text("gamma,alpha\n")
    assert stager.offered_demos((sandbox, regions), named) == ["alpha", "gamma"]
    assert "demo beta: not published" in capsys.readouterr().err


def test_the_tier_lists_name_only_demos_the_checkout_has():
    for path in stager.TIER_LISTS:
        for name in path.read_text().strip().split(","):
            assert (_NAMED / name / "demo.yaml").is_file(), f"{path.name}: {name}"


# -- the image and CI ------------------------------------------------------------------------------


def test_the_demo_image_is_the_app_image_with_the_staged_bundles_verified_inside_it():
    lines = [
        line.strip()
        for line in (_REPO / "docker" / "demo.Dockerfile").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert lines[0] == "ARG APP_IMAGE"
    assert lines[1] == "FROM ${APP_IMAGE} AS bundles"
    assert f"COPY --from=demo-bundles . {demo_image.BAKED}/" in lines
    second = lines.index("FROM bundles")
    # The bundles are verified in the first stage, before the templates are copied in.
    assert lines[second - 1] == f"RUN python -m provisa.core.demo_image verify {demo_image.BAKED}"


def test_the_demo_image_carries_the_prepared_templates_in_a_second_stage_verified_last():
    lines = [
        line.strip()
        for line in (_REPO / "docker" / "demo.Dockerfile").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    second = lines.index("FROM bundles")
    after = lines[second + 1 :]
    assert f"COPY --from=demo-templates . {demo_image.TEMPLATES}/" in after
    assert f"ENV {demo_image.TEMPLATES_ENV}={demo_image.TEMPLATES}" in after
    # A template that is not the one the tier imports fails the build: the build's last step.
    assert lines[-1] == (
        f"RUN python -m provisa.core.demo_image verify-templates {demo_image.BAKED}"
    )


def test_ci_stages_and_builds_the_demo_image_from_the_app_image_it_built():
    workflow = yaml.safe_load((_REPO / ".github" / "workflows" / "docker-image.yml").read_text())
    steps = workflow["jobs"]["image"]["steps"]
    # Before the checkout, only the refusal of a dispatch that publishes and names demos.
    assert steps[0]["if"] == "inputs.publish && inputs.demos != ''"
    assert steps[1]["uses"] == "actions/checkout@v4"
    assert steps[1]["with"]["fetch-depth"] == 0, "staging places each bundle's commit in history"
    runs = [str(step.get("run", "")) for step in steps]
    app = next(i for i, run in enumerate(runs) if "-t provisa/provisa:ci ." in run)
    stage = next(i for i, run in enumerate(runs) if "scripts/demo_image.py stage" in run)
    build = next(i for i, run in enumerate(runs) if "docker/demo.Dockerfile" in run)
    assert app < stage < build
    assert '--commit "$GITHUB_SHA"' in runs[stage]
    assert "--build-arg APP_IMAGE=provisa/provisa:ci" in runs[build]
    assert re.search(r"--build-context demo-bundles=\S+", runs[build])
    assert "push" not in runs[build].split()


def test_ci_prepares_every_template_in_the_app_image_then_opens_every_demo_in_the_demo_image():
    workflow = yaml.safe_load((_REPO / ".github" / "workflows" / "docker-image.yml").read_text())
    steps = workflow["jobs"]["image"]["steps"]
    runs = [str(step.get("run", "")) for step in steps]
    stage = next(i for i, run in enumerate(runs) if "scripts/demo_image.py stage" in run)
    prepare = next(i for i, run in enumerate(runs) if "scripts/demo_image.py prepare" in run)
    build = next(i for i, run in enumerate(runs) if "docker/demo.Dockerfile" in run)
    opened = next(i for i, run in enumerate(runs) if "scripts/demo_image.py open" in run)
    assert stage < prepare < build < opened
    # Prepared by the app image just built, from the bundles just staged.
    assert "--image provisa/provisa:ci" in runs[prepare]
    staged_to = re.search(r'--out "?(\S+?)"?(\s|$)', runs[stage]).group(1)
    assert f'--staged "{staged_to}"' in runs[prepare]
    templates = re.search(r'--out "?(\S+?)"?(\s|$)', runs[prepare]).group(1)
    assert f'--build-context demo-templates="{templates}"' in runs[build]
    # Every demo is opened against the demo image built, reading the stores prepare left up.
    assert "--image provisa/provisa-demo:ci" in runs[opened]
    work = re.search(r'--work "?(\S+?)"?(\s|$)', runs[prepare]).group(1)
    assert f'--prepared-work "{work}"' in runs[opened]


# -- the prepared templates ------------------------------------------------------------------------


def _export(templates: Path, name: str, version: str) -> Path:
    from provisa.core.template_export import FOLDER, POST_DATA, PRE_DATA, TemplateExport

    home = templates / name
    home.mkdir(parents=True)
    TemplateExport(f"sbxtpl{name}", version, [], {}, {}, {}).write(home)
    for f in (PRE_DATA, POST_DATA, FOLDER):
        (home / f).write_text("")
    return home


def _this_image(version: str) -> str:
    from provisa.core.schema_org import ddl_fingerprint

    return f"{version}@{bundles.running_provisa()}@{ddl_fingerprint()}"


def test_templates_prepared_by_this_image_for_the_staged_versions_verify(tmp_path):
    root = _staged(tmp_path, weblogs="1-aaaa")
    templates = root / "templates"
    _export(templates, "weblogs", _this_image("1-aaaa"))
    assert demo_image.verify(root) == []
    assert demo_image.verify_templates(root, templates) == []


def test_a_template_prepared_by_other_code_fails_the_image_build(tmp_path, capsys):
    root = _staged(tmp_path, weblogs="1-aaaa")
    templates = root / "templates"
    _export(templates, "weblogs", "1-aaaa@0.0.1@0123456789abcdef")
    code = demo_image._main(["verify-templates", str(root), "--templates", str(templates)])
    assert code == 1
    err = capsys.readouterr().err
    assert "weblogs: prepared for 1-aaaa@0.0.1@0123456789abcdef" in err


def test_a_template_of_a_demo_not_staged_or_of_another_version_fails_the_image_build(tmp_path):
    root = _staged(tmp_path, weblogs="1-aaaa")
    templates = root / "templates"
    _export(templates, "weblogs", _this_image("0-old"))
    _export(templates, "stranger", _this_image("1-bbbb"))
    problems = demo_image.verify_templates(root, templates)
    assert any(p.startswith("weblogs: prepared for 0-old@") for p in problems)
    assert "stranger: a template is prepared but its bundle is not staged" in problems


def test_an_image_with_no_prepared_template_fails_its_build(tmp_path):
    root = _staged(tmp_path, weblogs="1-aaaa")
    assert demo_image.verify_templates(root, root / "templates") == [
        f"{root / 'templates'} holds no prepared template"
    ]


def test_a_template_that_fails_to_prepare_fails_the_job(tmp_path, monkeypatch, capsys):
    """The preparing run in the app image exits non-zero naming the template; the job's prepare
    step fails with it, and no templates are handed to the image build."""
    staged = _staged(tmp_path, weblogs="1-aaaa")
    monkeypatch.setattr(stager, "prepared_demos", lambda staged: ["weblogs"])
    ran: list[list[str]] = []

    class _Done:
        def __init__(self, code: int, stdout: str = "") -> None:
            self.returncode = code
            self.stdout = stdout
            self.stderr = ""

    def _run(cmd, **kwargs):
        ran.append(list(cmd))
        if cmd[:2] == ["docker", "run"]:
            return _Done(1)  # the preparing run in the image fails
        if "logs" in cmd:
            return _Done(0, "kafka-log-line\n")
        return _Done(0)  # the stores start; what reports on them answers

    monkeypatch.setattr(stager.subprocess, "run", _run)
    monkeypatch.setattr(stager, "_config_vars", lambda bundles, staged, demos: [])
    out = tmp_path / "templates"
    code = stager.main(
        [
            "prepare",
            "--staged",
            str(staged),
            "--image",
            "provisa/provisa:ci",
            "--work",
            str(tmp_path / "work"),
            "--out",
            str(out),
        ]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert "the templates were not all prepared in provisa/provisa:ci" in err
    assert not out.exists()
    image_run = next(cmd for cmd in ran if cmd[:2] == ["docker", "run"])
    assert "provisa.api.demo_template_prepare" in image_run and "prepare" in image_run
    assert image_run[image_run.index("--demos") + 1] == "weblogs"
    # The longest the preparation goes with no template changing state, not its total.
    assert float(image_run[image_run.index("--timeout") + 1]) == 900
    # The stores it read are reported as they were when it failed: the shared Kafka's own log
    # and the end offsets it answers from inside its container among them.
    assert "the demo stores when the preparation failed" in err
    assert "kafka-log-line" in err
    after = ran[ran.index(image_run) + 1 :]
    assert any(cmd[:2] == ["docker", "logs"] and cmd[-1].endswith("-kafka-1") for cmd in after)
    assert any("kafka-get-offsets" in cmd for cmd in after)
    # REQ-2323: an org's code bundles are installed in the org's own folder under /work, so the
    # run mounts nothing over the image's runtime-deps cache.
    mounts = [image_run[i + 1] for i, arg in enumerate(image_run) if arg == "-v"]
    assert not [m for m in mounts if "code-bundles" in m], mounts
    assert not (tmp_path / "work" / "code-bundles").exists()


def test_the_templates_prepared_are_those_the_sandbox_tier_serves():
    listed = stager.offered_demos((stager.SANDBOX_TIER_LIST,))
    staged = demo_image.StagedDemos(_COMMIT, {name: "1-aaaa" for name in listed})
    assert stager.prepared_demos(staged) == listed
    partial = demo_image.StagedDemos(_COMMIT, {listed[0]: "1-aaaa"})
    if len(listed) > 1:
        with pytest.raises(stager.StageError, match="offers demos not staged"):
            stager.prepared_demos(partial)


@pytest.fixture
def store_ports():
    """Two ports the stager can hold and nothing else on the machine is given: chosen by the OS and
    kept bound for the whole test. Bound on every address with SO_REUSEADDR and never listening,
    which is what lets the stager's own SO_REUSEADDR bind of 127.0.0.1 share them."""
    with socket.socket() as first, socket.socket() as second:
        for reserved in (first, second):
            reserved.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            reserved.bind(("0.0.0.0", 0))
        yield first.getsockname()[1], second.getsockname()[1]


def test_the_demos_are_opened_on_stores_moved_from_where_the_templates_were_prepared(
    tmp_path, monkeypatch, store_ports
):
    """Opened where they were prepared -- the same machine, the same ports -- templates holding the
    build's addresses passed, and refused every read on the node (2026-12-12)."""
    prepared_at, moved_to = store_ports
    prepared = tmp_path / "prepare"
    bundles_dir = prepared / "data" / "demo-bundles"
    version = "202612060132-fc5ee8fc5"
    _bake(bundles_dir, "affirmation", version)
    demo_image.StagedDemos(_COMMIT, {"affirmation": version}).write(bundles_dir)
    where = bundles_dir / "affirmation" / version / "stores.env"
    where.write_text(f"AFFIRMATION_PG_HOST=127.0.0.1\nAFFIRMATION_PG_PORT={prepared_at}\n")
    monkeypatch.setattr(stager, "prepared_demos", lambda staged, listed=None: ["affirmation"])
    monkeypatch.setattr(stager, "_config_vars", lambda *a: [])

    class _Nothing:
        stdout = ""

    monkeypatch.setattr(stager.subprocess, "run", lambda *a, **k: _Nothing())

    def _start(root):
        where.write_text(f"AFFIRMATION_PG_HOST=127.0.0.1\nAFFIRMATION_PG_PORT={moved_to}\n")

    monkeypatch.setattr(stager, "start_stores", _start)
    opened: list[str] = []

    def _open(image, work, passed, command, demos, timeout, *extra):
        if command != "open":
            return 0
        home = work / "data" / "demo-bundles" / "affirmation" / version
        opened.append((home / "stores.env").read_text())
        return 0

    monkeypatch.setattr(stager, "_in_image", _open)
    stager.open_every_demo(prepared, "provisa/provisa-demo:ci", tmp_path / "open", 60)
    assert f"AFFIRMATION_PG_PORT={moved_to}\n" in opened[0]

    # One started again where it was proves nothing: refused by name, and no demo is opened.
    with pytest.raises(stager.StageError, match="affirmation.AFFIRMATION_PG_PORT"):
        stager.open_every_demo(prepared, "provisa/provisa-demo:ci", tmp_path / "again", 60)
    assert len(opened) == 1


def test_the_regions_demos_are_opened_on_the_regions_tier_whatever_the_other_tier_did(
    tmp_path, monkeypatch
):
    """retail was staged and never opened by the image's check, so an image whose retail bundle
    lacked what its tour reads was published and deployed (cloud.provisa.dev, 2026-12-13)."""
    prepared = tmp_path / "prepare"
    bundles_dir = prepared / "data" / "demo-bundles"
    offered = stager.offered_demos()
    demo_image.StagedDemos(_COMMIT, {name: "1-aaaa" for name in offered}).write(_made(bundles_dir))
    monkeypatch.setattr(stager, "_config_vars", lambda *a: [])
    monkeypatch.setattr(stager, "move_stores", lambda *a: None)
    ran: dict[str, list[str]] = {}
    answers = {"open": 0, "open-regions": 0}

    def _open(image, work, passed, command, demos, timeout, *extra):
        ran[command] = demos
        return answers[command]

    monkeypatch.setattr(stager, "_in_image", _open)
    opened = stager.open_every_demo(prepared, "provisa/provisa-demo:ci", tmp_path / "a", 60)
    assert "retail" in ran["open-regions"] and "retail" not in ran["open"]
    assert sorted(opened) == sorted(offered)  # every demo the image carries is opened

    answers.update({"open": 1, "open-regions": 1})
    ran.clear()
    with pytest.raises(stager.StageError, match=r"open: 1, open-regions: 1"):
        stager.open_every_demo(prepared, "provisa/provisa-demo:ci", tmp_path / "b", 60)
    assert set(ran) == {"open", "open-regions"}


def test_named_demos_alone_are_opened_and_one_not_held_is_refused(tmp_path, monkeypatch):
    prepared = tmp_path / "prepare"
    offered = stager.offered_demos()
    demo_image.StagedDemos(_COMMIT, {name: "1-aaaa" for name in offered}).write(
        _made(prepared / "data" / "demo-bundles")
    )
    monkeypatch.setattr(stager, "_config_vars", lambda *a: [])
    monkeypatch.setattr(stager, "move_stores", lambda *a: None)
    ran: dict[str, list[str]] = {}

    def _open(image, work, passed, command, demos, timeout, *extra):
        ran[command] = demos
        return 0

    monkeypatch.setattr(stager, "_in_image", _open)

    def _main(work: str, demos: str) -> int:
        ran.clear()
        given = ["--prepared-work", str(prepared), "--image", "i", "--work", str(tmp_path / work)]
        return stager.main(["open", *given, "--demos", demos])

    assert _main("a", "opioids,pharma,opioids") == 0
    assert ran == {"open": ["opioids", "pharma", "opioids"]}
    assert _main("b", "retail,opioids") == 0
    assert ran == {"open": ["opioids"], "open-regions": ["retail"]}
    assert _main("c", "") == 0  # a push names none: every demo
    assert sorted(name for demos in ran.values() for name in demos) == sorted(offered)
    assert _main("d", "nosuch") == 2 and ran == {}


def _made(directory: Path) -> Path:
    directory.mkdir(parents=True)
    return directory
