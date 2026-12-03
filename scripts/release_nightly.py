# Copyright (c) 2026 Kenneth Stott
# Canary: 0ed0c2b4-1f2b-4fbc-aea8-2853d1b0563f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The nightly alpha's start (REQ-1989): a release branch cut from main's newest commit.

Run by .github/workflows/alpha-nightly.yml, from a clone that can push. In order:

1. A scheduled run goes on only if its cron is the one for New York's current UTC offset: the
   workflow holds one cron for each offset, because a cron is in UTC and 17:00 in New York is not
   one hour of it all year.
2. No new release while a failed one is not cleaned up (maintainer 2026-12-02). Published alphas
   keep their branches, so a branch is no sign of an open alpha. The night is skipped, each
   offender named with its reason in the log, for: a release branch with no tag of its version
   (nothing is converging when the nightly runs, so it is a failed release); a tagged version
   whose GitHub release is missing, still a draft, or lacks its installer assets. A published,
   tagged alpha never blocks.
3. With no alpha open, the last alpha is the highest tag. When it already holds main, or matches
   main (a shipped release merged back, or a fix cascaded to main, adds a commit and changes
   nothing), main has not moved and the night is skipped.
4. The next alpha number is taken above that tag.
5. release/<version> is pushed at origin/main's commit, everything on main to that point. It is
   a cut: no commit is made and nothing is ever forced.

With ``--next`` it only prints ``version=<tag>``, the number step 4 would take, and pushes nothing:
the nightly on main (.github/workflows/nightly-main.yml) names its packaging dry run with it.

Prints ``version=<tag>`` or ``skip=true`` for the step's outputs, which is why the open branch is
named on stderr: stdout is appended to $GITHUB_OUTPUT. Exits 2, pushing nothing, on a refused
push, on a release above the last alpha (alpha numbering ends at the first beta release), or when
no alpha can be found to number from.
"""

# Requirements: REQ-1989
from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404 - argv-list git invocations only, never shell=True
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_NEW_YORK = ZoneInfo("America/New_York")
_HOUR = 17
_RELEASE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?$")
_STAGES = {"alpha": 0, "beta": 1, "rc": 2, None: 3}


def _release_assets(version: str) -> list[str]:
    """The installer assets a published release holds (names from .github/actions/release-metadata)."""
    return [
        f"Provisa-{version}-macOS.dmg",
        f"Provisa-{version}-linux-x86_64.AppImage",
        f"Provisa-{version}-windows-x64.exe",
        f"provisa-jdbc-{version}.jar",
    ]


class NightRefused(Exception):
    pass


def due(schedule: str, now: datetime) -> bool:
    """Whether ``schedule``, the cron that fired, is the one for New York's offset at ``now``."""
    offset = now.astimezone(_NEW_YORK).utcoffset()
    assert offset is not None
    return schedule == f"0 {_HOUR - int(offset.total_seconds() // 3600)} * * *"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )


def _required(repo: Path, *args: str) -> str:
    done = _git(repo, *args)
    if done.returncode != 0:
        raise NightRefused(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def _order(version: str) -> tuple[int, int, int, int, int]:
    match = _RELEASE.match(version)
    assert match is not None, version
    major, minor, patch, stage, number = match.groups()
    return int(major), int(minor), int(patch), _STAGES[stage], int(number or 0)


def _tags(repo: Path) -> list[str]:
    return [t for t in _required(repo, "tag", "--list", "v*").split() if _RELEASE.match(t)]


def _branches(repo: Path) -> list[str]:
    """The versions with a release branch on origin."""
    return [
        b
        for b in _required(
            repo,
            "for-each-ref",
            "--format=%(refname:strip=4)",
            "refs/remotes/origin/release/",
        ).split()
        if _RELEASE.match(b)
    ]


def _last_alpha(releases: list[str]) -> str:
    """The highest alpha among ``releases``, refused when a release stands above it."""
    alphas = [v for v in releases if "-alpha." in v]
    if not alphas:
        raise NightRefused("no alpha tag or open alpha branch to number the next alpha from")
    last = max(alphas, key=_order)
    above = [v for v in releases if _order(v) > _order(last)]
    if above:
        raise NightRefused(
            f"alpha numbering ends at the first beta release, and {max(above, key=_order)} "
            f"is above the last alpha {last}"
        )
    return last


def _release_problem(version: str) -> str | None:
    """Why the tagged ``version``'s GitHub release is not a complete publication, else None."""
    done = subprocess.run(  # nosec B603 B607 - fixed gh argv, no shell
        ["gh", "release", "view", version, "--json", "isDraft,assets"],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        if "release not found" in done.stderr:
            return "its GitHub release is missing"
        raise NightRefused(f"gh release view {version}: {done.stderr.strip()}")
    release = json.loads(done.stdout)
    if release["isDraft"]:
        return "its GitHub release is still a draft"
    held = {a["name"] for a in release["assets"]}
    missing = [n for n in _release_assets(version) if n not in held]
    if missing:
        return f"its GitHub release lacks assets: {', '.join(missing)}"
    return None


def _failed_releases(tags: list[str], branches: list[str], last: str) -> list[str]:
    """Each failed release, named with its reason: a release branch with no tag, or a tagged
    version (one with a kept branch, or the last alpha) whose publication is not complete."""
    failed = [
        f"release/{b}: no tag of its version, so it never shipped"
        for b in sorted((b for b in branches if b not in tags), key=_order)
    ]
    for version in sorted({last, *(b for b in branches if b in tags)}, key=_order):
        problem = _release_problem(version)
        if problem:
            failed.append(f"{version}: {problem}")
    return failed


def _main_moved(repo: Path, ref: str) -> bool:
    main = "refs/remotes/origin/main"
    if _git(repo, "merge-base", "--is-ancestor", main, ref).returncode == 0:
        return False
    return _git(repo, "diff", "--quiet", ref, main).returncode != 0


def _next(version: str) -> str:
    stem, number = version.rsplit(".", 1)
    return f"{stem}.{int(number) + 1}"


def _cut(repo: Path, version: str) -> None:
    """release/<version> is main at its newest commit."""
    _required(
        repo, "push", "-q", "origin", f"refs/remotes/origin/main:refs/heads/release/{version}"
    )


def _fetch(repo: Path) -> None:
    _required(
        repo, "fetch", "-q", "--prune", "--tags", "origin", "+refs/heads/*:refs/remotes/origin/*"
    )


def upcoming(repo: Path) -> str:
    """The next release's number, as start() would cut it: above the last alpha, tagged or open.
    The nightly on main builds its packaging dry run under it (REQ-1989, amended 2026-11-22)."""
    _fetch(repo)
    return _next(_last_alpha(_tags(repo) + _branches(repo)))


def start(repo: Path) -> str | None:
    """The version started tonight, or None when a failed release stands or main has not moved."""
    _fetch(repo)
    tags = _tags(repo)
    branches = _branches(repo)
    last = _last_alpha(tags + branches)
    failed = _failed_releases(tags, branches, last)
    if failed:
        print(
            "skipping the night: a failed release is not cleaned up: " + "; ".join(failed),
            file=sys.stderr,
        )
        return None
    if not _main_moved(repo, f"refs/tags/{last}"):
        return None
    version = _next(last)
    _cut(repo, version)
    return version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start the nightly alpha.")
    parser.add_argument("--repo", type=Path, default=Path("."), help="the repository (default: .)")
    parser.add_argument("--schedule", default="", help="the cron that fired; empty on a dispatch")
    parser.add_argument(
        "--next", action="store_true", help="print the next release's number; cut nothing"
    )
    args = parser.parse_args(argv)
    if args.next:
        try:
            print(f"version={upcoming(args.repo)}")
        except NightRefused as refused:
            print(f"ERROR: {refused}", file=sys.stderr)
            return 2
        return 0
    if args.schedule and not due(args.schedule, datetime.now(_NEW_YORK)):
        print("skip=true")
        return 0
    try:
        version = start(args.repo)
    except NightRefused as refused:
        print(f"ERROR: {refused}", file=sys.stderr)
        return 2
    print(f"version={version}" if version else "skip=true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
