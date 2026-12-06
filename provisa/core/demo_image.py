# Copyright (c) 2026 Kenneth Stott
# Canary: a20d2a52-b525-4ce2-9991-f864c5bfde3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The demo image: the app image with one build's demo bundles baked in (REQ-2006).

The sandbox and regions tiers run a demo image built per release, and per deployed commit for
cloud.provisa.dev (docker/demo.Dockerfile). Its bundles are staged by ``scripts/demo_image.py
stage`` -- for each published demo the tiers offer, the newest bundle built from the image's commit
or an ancestor of it -- into one directory, ``BAKED``, beside a record of what was staged
(``RECORD``: the commit and each demo's version). Code and demos cannot drift: they are one image,
and a rollback runs the previous image.

``python -m provisa.core.demo_image verify <dir>`` runs inside the image as its build's last step:
each staged bundle is one this Provisa reads (provisa.core.demo_bundles.check_runs_here) and its
config.yaml one this Provisa accepts (provisa.core.demo_config_check). A bundle that fails fails
the image build, never a running server.
"""

# Requirements: REQ-2006

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

#: Where the demo image holds its bundles: ``<BAKED>/<name>/<version>`` and the record.
BAKED = Path("/opt/provisa/demo-image")
#: Where the demo image holds each demo's prepared template, one export per demo
#: (provisa.core.template_export), copied in by docker/demo.Dockerfile's second stage.
TEMPLATES = BAKED / "templates"
#: The variable the demo image sets to :data:`TEMPLATES`: a tier with it imports each template.
TEMPLATES_ENV = "PROVISA_DEMO_TEMPLATES"
#: What the staging wrote: ``{"commit": <sha>, "demos": {<name>: <version>}}``.
RECORD = "demo-image.json"
_COMMIT = re.compile(r"^[0-9a-f]{40}$")


def prepared_templates() -> Path | None:
    """Where the demo image this process runs in holds its prepared templates
    (``$PROVISA_DEMO_TEMPLATES``); None where it is unset -- a tier that prepares its templates
    itself. Set but not a directory is refused: the image is broken."""
    import os

    stated = os.environ.get(TEMPLATES_ENV)
    if not stated:
        return None
    root = Path(stated)
    if not root.is_dir():
        raise DemoImageError(f"{TEMPLATES_ENV}={stated} is not a directory")
    return root


class DemoImageError(Exception):
    """The staged demo bundles are not an image's; the message names why."""


@dataclass(frozen=True)
class StagedDemos:
    commit: str
    demos: dict[str, str]

    @classmethod
    def read(cls, root: Path) -> StagedDemos:
        path = root / RECORD
        if not path.is_file():
            raise DemoImageError(f"{root} holds no {RECORD}: no demo bundles were staged into it")
        data = json.loads(path.read_text())
        commit = data.get("commit")
        demos = data.get("demos")
        if not isinstance(commit, str) or not _COMMIT.match(commit):
            raise DemoImageError(f"{path}: {commit!r} is not a commit")
        if not isinstance(demos, dict) or not demos:
            raise DemoImageError(f"{path} names no demos")
        return cls(commit, {str(k): str(v) for k, v in demos.items()})

    def write(self, root: Path) -> None:
        if not _COMMIT.match(self.commit):
            raise DemoImageError(f"{self.commit!r} is not a commit")
        if not self.demos:
            raise DemoImageError("a demo image holds at least one demo")
        record = {"commit": self.commit, "demos": dict(sorted(self.demos.items()))}
        (root / RECORD).write_text(json.dumps(record, indent=2) + "\n")


def verify(root: Path) -> list[str]:
    """What is wrong with the bundles staged in ``root``, each named by its demo; none when every
    one is the version the record names, one this Provisa reads, and a config it accepts."""
    from provisa.core.demo_bundles import (
        MANIFEST_FILE,
        BundleError,
        BundleManifest,
        check_runs_here,
        running_provisa,
    )
    from provisa.core.demo_config_check import check_config

    staged = StagedDemos.read(root)
    problems: list[str] = []
    unlisted = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name not in staged.demos)
    problems.extend(f"{name}: staged but not in {RECORD}" for name in unlisted)
    running = running_provisa()
    for name, version in sorted(staged.demos.items()):
        home = root / name / version
        if not (home / MANIFEST_FILE).is_file():
            problems.append(f"{name}: {version} is not staged ({home})")
            continue
        others = sorted(p.name for p in (root / name).iterdir() if p.name != version)
        if others:
            problems.append(f"{name}: other versions staged beside {version}: {', '.join(others)}")
        manifest = BundleManifest.read(json.loads((home / MANIFEST_FILE).read_text()))
        if (manifest.demo, manifest.version) != (name, version):
            problems.append(
                f"{name}: {home} holds {manifest.demo} {manifest.version}, not {name} {version}"
            )
            continue
        try:
            check_runs_here(manifest, running)
        except BundleError as refused:
            problems.append(f"{name}: {refused}")
            continue
        problems.extend(f"{name}: {problem}" for problem in check_config(home))
    return problems


def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Check the demo bundles baked into a demo image.")
    sub = parser.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify", help="fail unless every staged bundle is one this Provisa serves")
    v.add_argument("root", type=Path, nargs="?", default=BAKED)
    args = parser.parse_args(argv)
    try:
        problems = verify(args.root)
    except DemoImageError as refused:
        print(f"ERROR: {refused}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"ERROR: {problem}", file=sys.stderr)
    if problems:
        return 1
    staged = StagedDemos.read(args.root)
    print(f"demo image: {len(staged.demos)} demos of {staged.commit} verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
