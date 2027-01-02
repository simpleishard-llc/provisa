# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 1fb6c140-e7d9-4a30-b51d-1b5eb37f0d93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The landed-branch reaper deletes exactly the branches whose work is on main."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from scripts.ci.reap_landed_branches import find_landed, is_protected, main

OLD = "2026-01-01T00:00:00+00:00"


def _git(repo: Path, *args: str, date: str = OLD) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_DATE": date,
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def _commit(repo: Path, name: str, text: str, date: str = OLD) -> None:
    (repo / name).write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", f"{name}: {text}", date=date)


@pytest.fixture()
def clone(tmp_path: Path) -> Path:
    """A clone of a bare origin holding one branch per case."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    _git(work, "checkout", "-q", "-b", "main")
    _commit(work, "base.txt", "base")
    _git(work, "push", "-q", "origin", "main")

    def branch(name: str, file: str, text: str, date: str = OLD) -> None:
        _git(work, "checkout", "-q", "-b", name, "main")
        _commit(work, file, text, date)
        _git(work, "push", "-q", "origin", name)
        _git(work, "checkout", "-q", "main")

    branch("feat/merged", "merged.txt", "m")
    _git(work, "merge", "-q", "--no-ff", "-m", "land merged", "feat/merged")
    branch("fix/picked", "picked.txt", "p")
    _commit(work, "between.txt", "b")  # so the pick is a new commit, not the branch tip
    _git(work, "cherry-pick", "fix/picked")
    # feat/noop reaches main's content through commits whose patches are not on main.
    branch("feat/noop", "noop.txt", "draft")
    _git(work, "checkout", "-q", "feat/noop")
    _commit(work, "noop.txt", "final")
    _git(work, "push", "-q", "origin", "feat/noop")
    _git(work, "checkout", "-q", "main")
    _commit(work, "noop.txt", "final")
    branch("feat/unlanded", "unlanded.txt", "u")
    branch("feat/young", "young.txt", "y", date=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    for protected in ("release/v1", "review/red-test", "bench/run", "wip/rescue", "keep/pin"):
        branch(protected, f"{protected.replace('/', '_')}.txt", "x")
        _git(work, "merge", "-q", "--no-ff", "-m", f"land {protected}", protected)
    _git(work, "push", "-q", "origin", "main")
    _git(work, "fetch", "-q", "--prune", "origin")
    return work


def test_it_finds_each_way_a_branch_lands_and_nothing_else(clone: Path) -> None:
    landed = find_landed(str(clone), "origin", "main", 6, time.time())
    assert {(x.branch, x.how) for x in landed} == {
        ("feat/merged", "ancestor"),
        ("fix/picked", "patches"),
        ("feat/noop", "noop"),
    }


def test_delete_removes_the_landed_branches_from_the_remote_only(clone: Path) -> None:
    assert main(["--repo", str(clone), "--delete"]) == 0
    heads = _git(clone, "ls-remote", "--heads", "origin").splitlines()
    left = {line.split("\trefs/heads/", 1)[1] for line in heads}
    assert left == {
        "main",
        "feat/unlanded",
        "feat/young",
        "release/v1",
        "review/red-test",
        "bench/run",
        "wip/rescue",
        "keep/pin",
    }


def _delete_on_origin(clone: Path, *branches: str) -> None:
    """Delete in the bare repository, as another deleter does: the clone still lists the branch."""
    for branch in branches:
        _git(clone.parent / "origin.git", "update-ref", "-d", f"refs/heads/{branch}")


def _on_origin(clone: Path) -> set[str]:
    heads = _git(clone, "ls-remote", "--heads", "origin").splitlines()
    return {line.split("\trefs/heads/", 1)[1] for line in heads}


@pytest.mark.parametrize(
    "gone", [("feat/merged",), ("feat/merged", "feat/noop", "fix/picked")], ids=["one", "all"]
)
def test_a_branch_gone_since_the_listing_counts_as_reaped(
    clone: Path, gone: tuple[str, ...]
) -> None:
    _delete_on_origin(clone, *gone)
    assert main(["--repo", str(clone), "--delete"]) == 0
    left = _on_origin(clone)
    assert not left & {"feat/merged", "feat/noop", "fix/picked"}
    assert {"main", "feat/unlanded", "feat/young"} <= left


@pytest.mark.parametrize("gone", [(), ("feat/merged",)], ids=["none-gone", "one-gone"])
def test_any_other_refusal_fails_with_its_text(clone: Path, gone: tuple[str, ...]) -> None:
    _git(clone.parent / "origin.git", "config", "receive.denyDeletes", "true")
    _delete_on_origin(clone, *gone)
    with pytest.raises(RuntimeError, match="deletion prohibited"):
        main(["--repo", str(clone), "--delete"])
    assert {"feat/noop", "fix/picked"} <= _on_origin(clone)


def test_without_delete_it_changes_nothing(clone: Path) -> None:
    before = _git(clone, "ls-remote", "origin")
    assert main(["--repo", str(clone)]) == 0
    assert _git(clone, "ls-remote", "origin") == before


@pytest.mark.parametrize(
    "branch",
    [
        "main",
        "release/v0.1.0",
        "nightly/main",
        "merge/hourly-1",
        "keep/x",
        "train/x",
        "review/x",
        "bench/x",
        "wip/x/2026-12-18",
    ],
)
def test_protected_branches(branch: str) -> None:
    assert is_protected(branch)


@pytest.mark.parametrize("branch", ["feat/x", "fix/x", "ci/x", "docs/x", "release-notes"])
def test_feature_branches_are_not_protected(branch: str) -> None:
    assert not is_protected(branch)
