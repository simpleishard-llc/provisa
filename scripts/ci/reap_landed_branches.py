# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 22822574-3e42-42e3-ba51-bc0f6a7ce3bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Delete remote branches whose work is already on main.

A branch is landed when its tip is an ancestor of main, when every one of its commits has a
patch-identical commit on main, or when merging it into main would change nothing. land3.sh deletes
the branch it lands, but a branch that reaches main any other way (an hourly batch, a release
cascade, a cherry-pick, a branch superseded by its fix branch) was left behind; this runs on every
push to main and on a schedule so none is.

Never deleted: main, release/*, nightly/*, merge/hourly-*, keep/*, train/*, review/* (red tests that
land through their fix branches), bench/* (result branches landed by hand), wip/*, and any branch
whose tip is younger than --min-age-hours (a job branch just cut from main has no commits yet and
passes the ancestor test).

land3.sh deletes branches while this runs, so a listed branch may be gone by the time of the push. It
counts as reaped. Any other refused deletion fails the run with git's text.

Usage: reap_landed_branches.py [--remote origin] [--main main] [--min-age-hours 6] [--delete]
Without --delete it only prints what it would delete.
"""

from __future__ import annotations

import argparse
import fnmatch
import subprocess
import sys
import time
from dataclasses import dataclass

PROTECTED = (
    "main",
    "release/*",
    "nightly/*",
    "merge/hourly-*",
    "keep/*",
    "train/*",
    "review/*",
    "bench/*",
    "wip/*",
)

# One push per this many branches: a push names every ref on its command line.
DELETE_BATCH = 50


@dataclass(frozen=True)
class Landed:
    branch: str
    how: str  # "ancestor", "patches" or "noop"


def git(repo: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["git", "-C", repo, *args], check=False, capture_output=True, text=True)
    if check and done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} exited {done.returncode}:\n{done.stderr}")
    return done


def is_protected(branch: str) -> bool:
    return any(fnmatch.fnmatchcase(branch, pattern) for pattern in PROTECTED)


def remote_branches(repo: str, remote: str) -> dict[str, int]:
    """Branch name -> tip committer time, for every branch of the remote."""
    out = git(
        repo,
        "for-each-ref",
        "--format=%(refname)\t%(committerdate:unix)",
        f"refs/remotes/{remote}/",
    ).stdout
    prefix = f"refs/remotes/{remote}/"
    branches: dict[str, int] = {}
    for line in out.splitlines():
        ref, ts = line.split("\t")
        name = ref[len(prefix) :]
        if name == "HEAD":
            continue
        branches[name] = int(ts)
    return branches


def how_landed(repo: str, main_ref: str, main_tree: str, ref: str) -> str | None:
    if git(repo, "merge-base", "--is-ancestor", ref, main_ref, check=False).returncode == 0:
        return "ancestor"
    cherry = git(repo, "cherry", main_ref, ref).stdout
    if not any(line.startswith("+") for line in cherry.splitlines()):
        return "patches"
    merged = git(repo, "merge-tree", "--write-tree", main_ref, ref, check=False)
    # Exit 1 is a conflict: the branch still changes something main has changed too.
    if merged.returncode == 0 and merged.stdout.split("\n", 1)[0] == main_tree:
        return "noop"
    return None


def find_landed(
    repo: str, remote: str, main: str, min_age_hours: float, now: float
) -> list[Landed]:
    main_ref = f"refs/remotes/{remote}/{main}"
    main_tree = git(repo, "rev-parse", f"{main_ref}^{{tree}}").stdout.strip()
    cutoff = now - min_age_hours * 3600
    landed: list[Landed] = []
    for branch, ts in sorted(remote_branches(repo, remote).items()):
        if branch == main or is_protected(branch) or ts > cutoff:
            continue
        how = how_landed(repo, main_ref, main_tree, f"refs/remotes/{remote}/{branch}")
        if how is not None:
            landed.append(Landed(branch, how))
    return landed


def delete(repo: str, remote: str, branches: list[str]) -> None:
    for i in range(0, len(branches), DELETE_BATCH):
        pending = branches[i : i + DELETE_BATCH]
        while pending:
            try:
                git(repo, "push", remote, "--delete", *pending)
                break
            except RuntimeError as refused:
                # git refuses the whole push when one branch is already gone: push the rest again.
                print(refused, file=sys.stderr)
                heads = git(repo, "ls-remote", "--heads", remote).stdout.splitlines()
                on_remote = {line.split("\trefs/heads/", 1)[1] for line in heads}
                left = [branch for branch in pending if branch in on_remote]
                if left == pending:
                    raise
                pending = left


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Delete remote branches whose work is on main.")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--main", default="main")
    parser.add_argument("--min-age-hours", type=float, default=6.0)
    parser.add_argument("--delete", action="store_true")
    args = parser.parse_args(argv)

    landed = find_landed(args.repo, args.remote, args.main, args.min_age_hours, time.time())
    for item in landed:
        print(f"{'delete' if args.delete else 'would delete'} {item.branch} ({item.how})")
    if args.delete and landed:
        delete(args.repo, args.remote, [item.branch for item in landed])
    print(f"{len(landed)} landed branch(es)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
