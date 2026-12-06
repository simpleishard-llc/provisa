# Copyright (c) 2026 Kenneth Stott
# Canary: 009d5a25-d732-45ca-afcd-32b2c6f5a28e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Stage one build's demo bundles for the demo image (REQ-2006).

``stage --commit SHA --out DIR``
    for each published demo the sandbox and regions tiers offer
    (packaging/linux/demo-stores/sandbox-tier-bundles and regions-tier-bundles; a demo whose
    demo.yaml says ``published: false`` is left out, named), the newest bundle published from SHA
    or a commit before it in this checkout's history is pulled into ``DIR/<name>/<version>``, and
    ``DIR/demo-image.json`` records the commit and each version (provisa.core.demo_image). A bundle
    built from a later commit, or from one outside that history (a dispatch on another branch), is
    never staged: code and its demos travel together. A published demo with no such bundle fails
    the staging, by name.

docker/demo.Dockerfile then copies DIR into the app image and verifies it there
(``python -m provisa.core.demo_image verify``).

Usage: python scripts/demo_image.py stage --commit "$(git rev-parse HEAD)" --out dist/demo-image
"""

# Requirements: REQ-2006

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO))

from provisa.core import demo_bundles as bundles  # noqa: E402
from provisa.core.demo_image import StagedDemos  # noqa: E402

#: The lists of the demos each tier offers.
TIER_LISTS = (
    _REPO / "packaging" / "linux" / "demo-stores" / "sandbox-tier-bundles",
    _REPO / "packaging" / "linux" / "demo-stores" / "regions-tier-bundles",
)
_NAMED = _REPO / "demo" / "named"


class StageError(Exception):
    """The demo image cannot be staged; the message names why."""


def offered_demos(lists: tuple[Path, ...] = TIER_LISTS, named: Path = _NAMED) -> list[str]:
    """The published demos the tiers offer, in their lists' order; one listed but not published
    is named on stderr and left out."""
    names: list[str] = []
    for path in lists:
        for name in path.read_text().replace("\n", ",").split(","):
            name = name.strip()
            if not name or name in names:
                continue
            spec = yaml.safe_load((named / name / "demo.yaml").read_text()) or {}
            if spec.get("published") is not True:
                print(f"demo {name}: not published; not staged", file=sys.stderr)
                continue
            names.append(name)
    return names


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(_REPO), *args], capture_output=True, text=True, check=False
    )


def built_before(version: str, commit: str) -> bool:
    """Whether bundle ``version`` was built from ``commit`` or a commit before it in this
    checkout's history."""
    built = version.rpartition("-")[2]
    if _git("cat-file", "-e", f"{built}^{{commit}}").returncode != 0:
        # Not in this history at all (a dispatch on a branch never merged): no ancestor of commit.
        return False
    done = _git("merge-base", "--is-ancestor", built, commit)
    if done.returncode not in (0, 1):
        raise StageError(f"git merge-base {built} {commit}: {done.stderr.strip()}")
    return done.returncode == 0


def versions_for(names: list[str], commit: str, registry: bundles.Registry) -> dict[str, str]:
    """For each demo of ``names``, the newest version published from ``commit`` or a commit
    before it. Refused by name when any demo has none."""
    shallow = _git("rev-parse", "--is-shallow-repository")
    if shallow.returncode != 0 or shallow.stdout.strip() != "false":
        raise StageError(
            f"{_REPO} is a shallow clone: a bundle's commit cannot be placed in its history"
        )
    if _git("cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        raise StageError(f"{commit} is not a commit of {_REPO}")
    chosen: dict[str, str] = {}
    missing: list[str] = []
    for name in names:
        version = next(
            (v for v in reversed(registry.versions(name)) if built_before(v, commit)), None
        )
        if version is None:
            missing.append(name)
        else:
            chosen[name] = version
    if missing:
        raise StageError(f"no bundle built at or before {commit} for: {', '.join(missing)}")
    return chosen


def stage(names: list[str], commit: str, out: Path, registry: bundles.Registry) -> StagedDemos:
    """Pull the bundle of each demo of ``names`` built for ``commit`` into ``out``, a new
    directory, and record them."""
    if out.exists():
        raise StageError(f"{out} exists; the demo image is staged into a new directory")
    chosen = versions_for(names, commit, registry)
    out.mkdir(parents=True)
    for name, version in chosen.items():
        target = out / name / version
        target.parent.mkdir()
        registry.pull(name, version, target, bundles.running_provisa())
        print(f"demo {name}: staged {version}")
    staged = StagedDemos(commit, chosen)
    staged.write(out)
    return staged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("stage", help="pull the bundles of a commit's build into a directory")
    s.add_argument("--commit", required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument(
        "--registry", default=os.environ.get("PROVISA_DEMO_REGISTRY", bundles.PUBLISHED_AT)
    )
    args = parser.parse_args(argv)
    try:
        staged = stage(offered_demos(), args.commit, args.out, bundles.Registry(args.registry))
    except (StageError, bundles.BundleError) as refused:
        print(f"ERROR: {refused}", file=sys.stderr)
        return 2
    print(f"staged {len(staged.demos)} demos of {staged.commit} into {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
