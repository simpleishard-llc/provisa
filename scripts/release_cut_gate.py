# Copyright (c) 2026 Kenneth Stott
# Canary: 86599bcf-2cf2-4c24-aac7-ebb379ca6f3e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Start "Release: cut" for a release whose cloud deploy would not be refused.

Run by the lead's publish script, in place of its own ``gh workflow run release-cut.yml``:

    python scripts/release_cut_gate.py --version v0.1.0-alpha.522 --sha <commit> \\
        --blockers release-blockers.tsv --queue job-queue.md

520 was published on 2026-12-23 and then refused by its own cloud deploy's first check: the fix it
needed had landed on main and not on the open release. The cut is started only when all of this
holds, and every refusal is printed before it exits 2:

- ``--sha``, the full commit the release was tested and built at, is the tip of the release branch;
- every fix marked for the version is on the release branch. A blocker row is
  ``version<TAB>job<TAB>why``; the job's last queue row says ``landed <sha> [on <branch>]`` (main
  when it names none). The fix is on the branch when its commit is in the branch's history, when a
  commit there was cherry-picked (``-x``) from its landing merge, or when each commit it landed is
  there in either way. A fix that is not is named with the commits the branch lacks. One ported
  by other means is marked by the job that ported it, whose row names the release branch;
- the commit's own ``scripts/deploy-cloud.sh release-check <sha>`` passes, run from a temporary
  worktree of that commit, as the release's deploy runs from a checkout of its tag. A commit whose
  script has no such arm is refused. It reads the deployment's variables as the deploy does
  (docs/ops/release-deploy.md): the same ``TF_VAR_*`` values must be set.

The branch's tip is read again just before the cut is started.
"""

# Requirements: REQ-1989, REQ-2421
from __future__ import annotations

import argparse
import re
import subprocess  # nosec B404 - argv-list git, gh and deploy-script invocations, never shell=True
import sys
import tempfile
from pathlib import Path

GITHUB_REPO = "simpleishard-llc/provisa"
CUT_WORKFLOW = "release-cut.yml"
_LANDED = re.compile(r"^landed ([0-9a-f]{7,40})(?: on (\S+))?", re.I)
_PICKED = re.compile(r"\(cherry picked from commit ([0-9a-f]{40})\)")
_LANDER_MERGE = re.compile(r"^Merge commit '[0-9a-f]{40}'")
_ARM = "release-check"


class GateRefused(Exception):
    pass


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )


def _required(repo: Path, *args: str) -> str:
    done = _git(repo, *args)
    if done.returncode != 0:
        raise GateRefused(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def _holds(repo: Path, commit: str, descendant: str) -> bool:
    """Whether ``commit`` is in ``descendant``'s history."""
    done = _git(repo, "merge-base", "--is-ancestor", commit, descendant)
    if done.returncode not in (0, 1):
        raise GateRefused(f"git merge-base {commit} {descendant}: {done.stderr.strip()}")
    return done.returncode == 0


def marked_jobs(blockers: Path, version: str) -> list[str]:
    """The jobs the blocker list marks for ``version``, in its order."""
    jobs = []
    for line in blockers.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cells = line.split("\t")
        if len(cells) < 2 or not cells[1].strip():
            raise GateRefused(f"{blockers.name}: not a version<TAB>job row: {line!r}")
        if cells[0].strip() == version:
            jobs.append(cells[1].strip())
    return jobs


def queue_status(queue: Path, job: str) -> str | None:
    """The status cell, the last one, of the job's newest queue row."""
    status = None
    for line in queue.read_text().splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) > 3 and cells[1] == job:
            status = cells[-2]
    return status


def _line(repo: Path, base: str) -> str:
    """The ref of the branch a fix landed on; a published release's branch is gone, its tag is not."""
    branch = f"refs/remotes/origin/{base}"
    if _git(repo, "rev-parse", "-q", "--verify", branch).returncode == 0:
        return branch
    tag = f"refs/tags/{base.removeprefix('release/')}"
    if (
        base.startswith("release/")
        and _git(repo, "rev-parse", "-q", "--verify", tag).returncode == 0
    ):
        return tag
    raise GateRefused(f"origin has no {base}, where the fix landed")


def _landing_merge(repo: Path, fix: str, line: str) -> str | None:
    """The lander's merge of ``fix`` into ``line`` ("Merge commit '<fix>'"), or None when the fix
    became the branch's tip itself, a fast-forward. A branch that later merges that tip has the fix
    as its second parent too, and its subject names the branch, not the fix."""
    for row in _required(repo, "rev-list", "--merges", "--parents", line, f"^{fix}").splitlines():
        merge, _, *merged = row.split()
        if fix in merged and fix in _required(repo, "log", "-1", "--format=%s", merge):
            return merge
    return None


def _before_fast_forward(repo: Path, fix: str) -> str:
    """The commit of the branch a fast-forwarded fix landed on, before it: what the fix last merged
    of it, or the lander's merge the fix was started on."""
    newest = _required(repo, "rev-list", "--first-parent", "--merges", "-n", "1", fix)
    if not newest:
        raise GateRefused(f"cannot tell which commits {fix[:10]} landed")
    if _LANDER_MERGE.match(_required(repo, "log", "-1", "--format=%s", newest)):
        return newest
    return f"{newest}^2"


def missing_commits(repo: Path, fix: str, base: str, release: str, picked: set[str]) -> list[str]:
    """The commits of a landed fix that ``release`` lacks, ``<sha> <subject>`` each; none when the
    fix is on it. ``picked``: every commit one on ``release`` was cherry-picked from."""
    if _holds(repo, fix, release):
        return []
    line = _line(repo, base)
    if not _holds(repo, fix, line):
        raise GateRefused(f"{fix[:10]} is not on {base}, where its row says it landed")
    landing = _landing_merge(repo, fix, line)
    if landing in picked:
        return []
    before = f"{landing}^1" if landing else _before_fast_forward(repo, fix)
    own = _required(repo, "rev-list", "--reverse", "--no-merges", fix, f"^{before}").split()
    if not own:
        raise GateRefused(f"cannot tell which commits {fix[:10]} landed")
    return [
        _required(repo, "log", "-1", "--format=%h %s", commit)
        for commit in own
        if commit not in picked and not _holds(repo, commit, release)
    ]


def fix_refusal(
    repo: Path, job: str, status: str | None, version: str, release: str, picked: set[str]
) -> str | None:
    """Why the fix of ``job`` holds the release, or None when the release branch has it."""
    if status is None:
        return f"{job}: no queue row"
    landed = _LANDED.match(status)
    if landed is None:
        return f"{job}: not landed ({status or 'no status'})"
    base = landed.group(2) or "main"
    try:
        fix = _required(repo, "rev-parse", "--verify", f"{landed.group(1)}^{{commit}}")
        missing = missing_commits(repo, fix, base, release, picked)
    except GateRefused as refused:
        return f"{job}: {refused}"
    if missing:
        return f"{job}: only on {base}, not on release/{version}: {'; '.join(missing)}"
    return None


def fix_refusals(repo: Path, version: str, release: str, blockers: Path, queue: Path) -> list[str]:
    jobs = marked_jobs(blockers, version)
    if not jobs:
        print(f"fixes: {blockers.name} marks none for {version}")
        return []
    picked = set(_PICKED.findall(_required(repo, "log", "--format=%B", release)))
    refusals = []
    for job in jobs:
        refusal = fix_refusal(repo, job, queue_status(queue, job), version, release, picked)
        if refusal is None:
            print(f"fixes: {job} is on release/{version}")
        else:
            refusals.append(refusal)
    return refusals


def deploy_refusal(repo: Path, sha: str) -> str | None:
    """Why the commit's own release-check refuses it, or None when it passed. Its output is shown."""
    with tempfile.TemporaryDirectory(prefix="release-cut-gate-") as parent:
        tree = Path(parent) / "tree"
        _required(repo, "worktree", "add", "-q", "--detach", str(tree), sha)
        try:
            script = tree / "scripts" / "deploy-cloud.sh"
            if not script.exists() or _ARM not in script.read_text():
                return (
                    f"{sha[:10]}'s own scripts/deploy-cloud.sh has no {_ARM} arm: bring it to the "
                    "release branch, which deploys itself with that script"
                )
            sys.stdout.flush()
            done = subprocess.run(["bash", str(script), _ARM, sha], cwd=tree)  # nosec B603 B607
        finally:
            _git(repo, "worktree", "remove", "--force", str(tree))
    if done.returncode != 0:
        return f"{_ARM} refused {sha[:10]} (exit {done.returncode}, each refusal above)"
    return None


def _tip(repo: Path, branch: str) -> str:
    """The branch's commit on origin now."""
    answer = _required(repo, "ls-remote", "--heads", "origin", f"refs/heads/{branch}")
    if not answer:
        raise GateRefused(f"origin has no branch {branch}")
    return answer.split()[0]


def _at_tip(repo: Path, branch: str, sha: str) -> None:
    tip = _tip(repo, branch)
    if tip != sha:
        raise GateRefused(f"{branch} is at {tip}, not at {sha}")


def gate(repo: Path, version: str, sha: str, blockers: Path, queue: Path) -> None:
    """Start the cut of ``version`` at ``sha``, or refuse with every reason."""
    branch = f"release/{version}"
    _at_tip(repo, branch, sha)
    _required(repo, "fetch", "-q", "--tags", "origin", "+refs/heads/*:refs/remotes/origin/*")
    refusals = fix_refusals(repo, version, sha, blockers, queue)
    refused = deploy_refusal(repo, sha)
    if refused is not None:
        refusals.append(refused)
    if refusals:
        raise GateRefused("\n".join(refusals))
    # The cut runs on the branch, not on a commit: one pushed during the checks is not what passed.
    _at_tip(repo, branch, sha)
    done = subprocess.run(  # nosec B603 B607 - fixed gh argv, no shell
        ["gh", "workflow", "run", CUT_WORKFLOW, "-R", GITHUB_REPO]
        + ["--ref", branch, "-f", f"version={version}"],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise GateRefused(f"gh workflow run {CUT_WORKFLOW}: {done.stderr.strip()}")
    print(f"started {CUT_WORKFLOW} on {branch} at {sha}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start a release's cut once it can be deployed.")
    parser.add_argument("--version", required=True, help="the release tag to cut")
    parser.add_argument("--sha", required=True, help="the full commit tested and built")
    parser.add_argument("--blockers", type=Path, required=True, help="version<TAB>job<TAB>why rows")
    parser.add_argument("--queue", type=Path, required=True, help="the job queue naming each sha")
    parser.add_argument("--repo", type=Path, default=Path("."), help="the repository (default: .)")
    args = parser.parse_args(argv)
    try:
        gate(args.repo, args.version, args.sha, args.blockers, args.queue)
    except GateRefused as refused:
        for reason in str(refused).splitlines():
            print(f"REFUSED: {reason}", file=sys.stderr)
        print(f"{args.version} is not cut", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
