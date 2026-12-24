# Copyright (c) 2026 Kenneth Stott
# Canary: f4a99393-9ed6-4178-8c07-eb7220d74feb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A release is cut only when its cloud deploy would not be refused (scripts/release_cut_gate.py).

520 was published and then refused by its own deploy's first check: the fix chosen for it had gone
to main and not to the open release. The gate runs here against real temporary Git repositories,
with a stand-in gh and a stand-in deploy-cloud.sh committed on the release branch."""

# Requirements: REQ-1989, REQ-2421
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_GATE = Path(__file__).resolve().parents[2] / "scripts" / "release_cut_gate.py"
_VERSION = "v0.1.0-alpha.522"
_BRANCH = f"release/{_VERSION}"

# The commit's own deploy script: it logs its call and the commit it runs from, then answers as the
# file `answer` committed beside it says.
_DEPLOY = """#!/usr/bin/env bash
# release-check <ref>
here="$(cd "$(dirname "$0")" && pwd)"
echo "$* at $(git -C "$here" rev-parse HEAD)" >> "$DEPLOY_LOG"
[ -z "${ON_CHECK:-}" ] || eval "$ON_CHECK"
cat "$here/answer" >&2
[ ! -s "$here/answer" ]
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class _Repo:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.origin = root / "origin.git"
        self.work = root / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.work], check=True)
        _git(self.work, "config", "user.name", "t")
        _git(self.work, "config", "user.email", "t@example.com")
        _git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / "scripts").mkdir()
        self.commit("start", **{"scripts/deploy-cloud.sh": _DEPLOY, "scripts/answer": ""})
        _git(self.work, "branch", _BRANCH)
        self.queue = root / "job-queue.md"
        self.queue.write_text("| # | job | status |\n")
        self.blockers = root / "release-blockers.tsv"
        self.blockers.write_text("# version<TAB>job<TAB>who decided\n")
        self.gh_log, self.deploy_log = root / "gh.log", root / "deploy.log"
        self.gh_log.write_text("")
        self.deploy_log.write_text("")
        (root / "bin").mkdir()
        gh = root / "bin" / "gh"
        gh.write_text(f'#!/usr/bin/env bash\necho "$*" >> {self.gh_log}\n')
        gh.chmod(0o755)

    def commit(self, subject: str, **files: str) -> str:
        for name, text in files.items():
            (self.work / name).write_text(text)
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", subject)
        return _git(self.work, "rev-parse", "HEAD")

    def land(self, job: str, *subjects: str, on: str = "main") -> tuple[list[str], str]:
        """A fix branch of one commit a subject, merged to ``on`` with a later commit after it, and
        its queue row; its commits and its landing merge."""
        _git(self.work, "checkout", "-q", "-b", f"fix/{job}", on)
        commits = [self.commit(s, **{f"{job}-{i}": s}) for i, s in enumerate(subjects)]
        _git(self.work, "checkout", "-q", on)
        self.commit(f"meanwhile {job}", **{f"other-{job}": "x"})
        # As the lander merges: the tested commit, by its sha, with Git's own subject.
        _git(self.work, "merge", "-q", "--no-ff", "--no-edit", commits[-1])
        merge = _git(self.work, "rev-parse", "HEAD")
        self.commit(f"after {job}", **{f"after-{job}": "x"})
        self.mark(job, f"landed {commits[-1][:10]} on {on} 2026-12-23")
        return commits, merge

    def mark(self, job: str, status: str, version: str = _VERSION) -> None:
        with self.queue.open("a") as queue:
            queue.write(f"| {job} | does a | b | fix/{job} | {status} |\n")
        with self.blockers.open("a") as blockers:
            blockers.write(f"{version}\t{job}\tmaintainer\n")

    def pick(self, *args: str) -> None:
        _git(self.work, "checkout", "-q", _BRANCH)
        _git(self.work, "cherry-pick", *args)

    def run(self, sha: str | None = None, **env: str) -> subprocess.CompletedProcess:
        _git(self.work, "push", "-q", "--all", "origin")
        sha = sha or _git(self.work, "rev-parse", _BRANCH)
        return subprocess.run(
            [sys.executable, str(_GATE), "--version", _VERSION, "--sha", sha]
            + ["--blockers", str(self.blockers), "--queue", str(self.queue)]
            + ["--repo", str(self.work)],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
                "DEPLOY_LOG": str(self.deploy_log),
                **env,
            },
        )

    def cuts(self) -> list[str]:
        return self.gh_log.read_text().splitlines()


@pytest.fixture
def repo(tmp_path: Path) -> _Repo:
    return _Repo(tmp_path)


_CUT = [
    f"workflow run release-cut.yml -R simpleishard-llc/provisa --ref {_BRANCH} -f version={_VERSION}"
]


def test_a_deployable_release_with_every_marked_fix_is_cut(repo):
    commits, _ = repo.land("key-fix", "fix: the key")
    repo.pick("-x", commits[0])
    done = repo.run()
    assert done.returncode == 0, done.stderr
    assert repo.cuts() == _CUT
    # The check ran once, on the exact commit, from a checkout of it that is gone again.
    sha = _git(repo.work, "rev-parse", _BRANCH)
    assert repo.deploy_log.read_text() == f"release-check {sha} at {sha}\n"
    assert len(_git(repo.work, "worktree", "list").splitlines()) == 1


def test_a_fix_only_on_main_is_named_and_nothing_is_cut(repo):
    """520: the deployment key fix had landed on main; its queue row read landed."""
    here, _ = repo.land("on-both", "fix: one")
    repo.land("key-fix", "fix: the key", "test: the key")
    repo.land("mail-fix", "fix: the mail")
    repo.pick("-x", here[0])
    done = repo.run()
    assert done.returncode == 2
    assert f"key-fix: only on main, not on {_BRANCH}: " in done.stderr
    assert "fix: the key" in done.stderr and "test: the key" in done.stderr
    # Each one is named, not only the first; the one that is there is not.
    assert "mail-fix: only on main" in done.stderr
    assert "on-both" not in done.stderr
    assert repo.cuts() == []


def test_a_fix_with_one_commit_left_behind_names_that_commit(repo):
    commits, _ = repo.land("key-fix", "fix: the key", "fix: the other half")
    repo.pick("-x", commits[0])
    done = repo.run()
    assert done.returncode == 2
    assert "fix: the other half" in done.stderr and "fix: the key" not in done.stderr
    assert repo.cuts() == []


def test_a_landing_merge_picked_whole_is_on_the_release(repo):
    _, merge = repo.land("key-fix", "fix: the key", "test: the key")
    repo.pick("-x", "-m", "1", merge)
    done = repo.run()
    assert done.returncode == 0, done.stderr
    assert repo.cuts() == _CUT


def _fast_forward(repo: _Repo, *, merge_main: bool) -> list[str]:
    """A fix that became main's tip itself, on a main another branch has fast-forwarded too, so its
    first-parent line is not the order the fixes landed in."""
    repo.land("before", "fix: another job's")
    if merge_main:
        _git(repo.work, "checkout", "-q", "-b", "fix/key-fix", "main~2")
    else:
        _git(repo.work, "reset", "-q", "--hard", "HEAD~1")
        _git(repo.work, "checkout", "-q", "-b", "fix/key-fix", "main")
    commits = [repo.commit(s, **{s[-3:]: s}) for s in ("fix: the key", "test: the key")]
    if merge_main:
        _git(repo.work, "merge", "-q", "-m", "Merge main into fix/key-fix", "main")
    tip = _git(repo.work, "rev-parse", "HEAD")
    _git(repo.work, "checkout", "-q", "main")
    _git(repo.work, "merge", "-q", "--ff-only", tip)
    # A later branch merges the tip the fix is: no landing of the fix.
    _git(repo.work, "checkout", "-q", "-b", "fix/later", "HEAD~1")
    repo.commit("fix: later", later="x")
    _git(repo.work, "merge", "-q", "-m", "Merge main into fix/later", "main")
    _git(repo.work, "checkout", "-q", "main")
    _git(repo.work, "merge", "-q", "--ff-only", "fix/later")
    repo.blockers.write_text("")
    repo.mark("key-fix", f"landed {tip[:10]} on main 2026-12-20")
    return commits


@pytest.mark.parametrize("merge_main", [True, False])
def test_a_fast_forwarded_fix_is_its_own_commits_alone(repo, merge_main):
    """The deployment key fix of 2026-12-20 was main's tip itself: its landing is no merge of it."""
    commits = _fast_forward(repo, merge_main=merge_main)
    done = repo.run()
    assert done.returncode == 2
    assert "fix: the key" in done.stderr and "test: the key" in done.stderr
    assert "another job's" not in done.stderr and "meanwhile" not in done.stderr
    repo.pick("-x", *commits)
    done = repo.run()
    assert done.returncode == 0, done.stderr
    assert repo.cuts() == _CUT


def test_a_fix_in_the_release_branchs_own_history_is_on_it(repo):
    repo.land("key-fix", "fix: the key", on=_BRANCH)
    done = repo.run()
    assert done.returncode == 0, done.stderr
    assert repo.cuts() == _CUT


def test_a_fix_landed_on_an_earlier_release_whose_branch_is_gone_is_looked_for_from_its_tag(repo):
    _git(repo.work, "branch", "release/v0.1.0-alpha.521", "main")
    repo.land("key-fix", "fix: the key", on="release/v0.1.0-alpha.521")
    _git(repo.work, "tag", "v0.1.0-alpha.521")
    _git(repo.work, "checkout", "-q", "main")
    _git(repo.work, "branch", "-q", "-D", "release/v0.1.0-alpha.521")
    _git(repo.work, "push", "-q", "origin", "v0.1.0-alpha.521")
    done = repo.run()
    assert done.returncode == 2
    assert "key-fix: only on release/v0.1.0-alpha.521, not on" in done.stderr
    assert "fix: the key" in done.stderr
    assert "meanwhile" not in done.stderr


@pytest.mark.parametrize("status", ["queued", "done; landing", "partly landed: commits past x"])
def test_a_marked_fix_that_has_not_landed_holds_the_release(repo, status):
    repo.mark("key-fix", status)
    done = repo.run()
    assert done.returncode == 2
    assert f"key-fix: not landed ({status})" in done.stderr
    assert repo.cuts() == []


def test_a_marked_job_with_no_queue_row_holds_the_release(repo):
    repo.blockers.write_text(f"{_VERSION}\tghost\tmaintainer\n")
    done = repo.run()
    assert done.returncode == 2
    assert "ghost: no queue row" in done.stderr
    assert repo.cuts() == []


def test_a_fix_marked_for_another_release_does_not_hold_this_one_and_none_marked_is_said(repo):
    repo.mark("later", "queued", version="v0.1.0-alpha.523")
    done = repo.run()
    assert done.returncode == 0, done.stderr
    assert f"release-blockers.tsv marks none for {_VERSION}" in done.stdout


def test_a_release_its_own_check_refuses_is_not_cut_whatever_mains_script_says(repo):
    """The deploy runs from the release's checkout: main's script answering well proves nothing."""
    _git(repo.work, "checkout", "-q", _BRANCH)
    sha = repo.commit("release", **{"scripts/answer": "release: terraform variable x\n"})
    _git(repo.work, "checkout", "-q", "main")
    repo.land("key-fix", "fix: the key")
    done = repo.run()
    assert done.returncode == 2
    assert "release: terraform variable x" in done.stderr
    assert f"release-check refused {sha[:10]}" in done.stderr
    # The missing fix is named in the same run.
    assert "key-fix: only on main" in done.stderr
    assert repo.cuts() == []
    assert len(_git(repo.work, "worktree", "list").splitlines()) == 1


def test_a_release_whose_script_has_no_check_is_refused_without_running_it(repo):
    _git(repo.work, "checkout", "-q", _BRANCH)
    repo.commit("old", **{"scripts/deploy-cloud.sh": 'echo ran >> "$DEPLOY_LOG"\n'})
    done = repo.run()
    assert done.returncode == 2
    assert "has no release-check arm" in done.stderr
    assert repo.deploy_log.read_text() == ""
    assert repo.cuts() == []


def test_a_commit_that_is_not_the_branchs_tip_is_refused_before_any_check(repo):
    tested = _git(repo.work, "rev-parse", _BRANCH)
    _git(repo.work, "checkout", "-q", _BRANCH)
    repo.commit("later", late="x")
    done = repo.run(sha=tested)
    assert done.returncode == 2
    assert f"not at {tested}" in done.stderr
    assert repo.deploy_log.read_text() == ""
    assert repo.cuts() == []


def test_a_branch_that_moves_during_the_checks_is_not_cut(repo):
    _git(repo.work, "checkout", "-q", "-b", "next", _BRANCH)
    moved = repo.commit("moved", late="x")
    push = f"git -C {repo.work} push -q origin {moved}:refs/heads/{_BRANCH}"
    done = repo.run(ON_CHECK=push)
    assert done.returncode == 2
    assert f"{_BRANCH} is at {moved}" in done.stderr
    assert repo.cuts() == []


def test_a_cut_github_refuses_to_start_is_a_failure(repo):
    gh = repo.root / "bin" / "gh"
    gh.write_text("#!/usr/bin/env bash\necho 'HTTP 403' >&2\nexit 1\n")
    done = repo.run()
    assert done.returncode == 2
    assert "HTTP 403" in done.stderr
