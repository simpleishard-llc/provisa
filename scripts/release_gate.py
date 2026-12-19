# Copyright (c) 2026 Kenneth Stott
# Canary: f2f80702-ab2a-469e-ab5c-bcf5abf88b60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The release gate of a cut (REQ-1989): which runs a release needs on its commit, and what a
run that is not green does to it.

Run by "Release: cut" (.github/workflows/release-cut.yml) and by the full-set gate of a release
build (.github/workflows/build-dmg.yml). A GREEN RUN OF THE SAME CODE COUNTS WHEREVER IT RAN
(REQ-1989, amended 2026-12-17): the latest run of a workflow on this commit, from any ref and
whatever event started it, decides first; when it is not green (failed, cancelled, running or never
run), a green run of the workflow on any ref at a commit with this commit's git tree counts, this
commit's own included, so a later run of unchanged code that the gate itself refused (a publishing
run) never takes a green one away and unchanged code is never rebuilt to satisfy the gate. A
workflow with neither takes a green run of it on any ref (REQ-1989, amended 2026-12-18: a fix
branch whose commit the release merged included) at an ancestor commit A, when every commit in
A..this commit is one of (REQ-1989, amended 2026-11-27: a documentation-only change needs no retest, a fix
runs only its own targeted tests):

- documentation only (docs/**, *.md, mkdocs.yml, and the release notes the UI bundles,
  provisa-ui/src/generated/releaseNotes.json, which the cut generates with them), or a change to ``ACCEPTS_PATH`` alone, which
  records proof and runs nothing;
- a clean merge, whose own combined diff is empty: the commits it brings in are judged one by one;
- listed in ``ACCEPTS_PATH`` with the targeted runs that proved it, every one of them completed
  successfully on the commit the entry names (the commit itself, a release commit containing it,
  or the fix branch's own commit the release took in).

Anything else leaves the workflow not green. The run proves the commit, not the branch name
(REQ-1989, amended 2026-12-09): a release branch started from another release branch's commit
inherits its proof, so an ancestor's run is looked for on this branch, on every other ``release/*``
branch of the origin and on the version's tag (amended 2026-12-17: the release build runs there),
and on any other ref (amended 2026-12-18: a fix branch's run at a commit the release merged is at
a commit of this release). Of the runs at a proper ancestor, the one at the nearest ancestor (fewest
commits to this one) is judged. Each accepted run is named in ``--out`` with its
branch, its commit and why every later commit is covered; the cut appends that file to the
release's notes.

- A beta or production release (any version without ``-alpha.``) ships at zero bugs: one run not
  green refuses the cut, by name, exiting 2.
- An alpha ships at the end of its time box with what is left listed: each run not green is
  reported and written to ``--out``, which the cut appends to the release's notes. Its dry-run
  build is the exception: the tag is made only after packaging, so an alpha that did not package
  is refused like any other release.

With ``--strict`` an alpha is judged as a beta: one run not green refuses, exiting 2. Every job that
uploads to PyPI or Maven Central runs it on the tag's commit first (REQ-1989, amended 2026-12-08,
PUBLISH ONLY WHAT PASSED): an alpha's listed failures may ship on its release page, never there.

With ``--list`` it prints the workflows of the version, one a line: the nightly starts those.

The nightly on main (REQ-1989, amended 2026-11-22) is gated here too. ``--nightly-dispatch``
starts every lane of ``NIGHTLY_LANES`` and ``NIGHTLY_REPORTED`` on ``nightly/main``, the branch .github/workflows/
nightly-main.yml pins at main's commit for the night, the packaging dry run built for the next
release's number and publishing nothing. ``--ready --sha <commit>`` is the release-ready summary
(.github/workflows/release-ready.yml): it prints each lane's runs on that one commit and exits 0
only when every one is green, naming the commit a release may be cut from; anything else exits 1.
A lane of ``NIGHTLY_REPORTED`` is listed beneath them and decides nothing.

``--published --version <tag>`` says whether a release is published: its GitHub release is out of
draft and every image of ``VERSION_IMAGES`` is in the registry at that tag (518 was undrafted
without its engine image, and the cloud shard pinned to that tag hit ImagePullBackOff). It exits 0
only then and names what is missing otherwise, exiting 1.
"""

# Requirements: REQ-1989
from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404 - argv-list gh invocations only, never shell=True
import sys
from pathlib import Path

_CORE = (
    "unit-tests.yml",
    "ui-unit-tests.yml",
    "lint.yml",
    "cve-audit.yml",
    "docker-image.yml",
    "build-dmg.yml",
)
# What a release branch runs on dispatch (a push to it starts only lint and requirements-ci). Beta
# and production need them green; an alpha lists what is left of them.
_FULL_SUITES = (
    "integration-suite.yml",
    "ui-e2e-core.yml",
    "ui-e2e-trino.yml",
    "ui-e2e-swap-amd64.yml",
    "conformance-bolt.yml",
    "conformance-cypher.yml",
    "conformance-drivers.yml",
    "conformance-flight-sql.yml",
    "conformance-functions.yml",
    "conformance-graphql.yml",
    "conformance-grpc.yml",
    "conformance-jsonapi.yml",
    "conformance-mcp.yml",
    "conformance-pgwire.yml",
    "conformance-rest.yml",
    "conformance-sparql.yml",
)
_PACKAGING = "build-dmg.yml"

#: The branch the nightly on main pins at main's commit for the night. A dispatch runs on a ref,
#: not a commit, and main moves while the night's lanes start; on this branch every lane tests the
#: same commit, and no push to main cancels one of them.
NIGHTLY_BRANCH = "nightly/main"
#: What runs each night on that one commit, by lane: a release is cut only from a night where
#: every lane is green (REQ-1989, amended 2026-11-22). Packaging is the whole release build as a
#: dry run -- build-dmg.yml's macOS, Windows and Linux AppImage legs, and its install of those
#: assets on a clean Linux host by scripts/install-host.sh, smoke-checked (REQ-2269) -- and the
#: DuckDB extensions.
NIGHTLY_LANES: dict[str, tuple[str, ...]] = {
    "unit": ("unit-tests.yml", "ui-unit-tests.yml"),
    "lint": ("lint.yml",),
    "requirements": ("requirements-ci.yml",),
    "integration": ("integration-suite.yml",),
    "e2e": ("ui-e2e-core.yml", "ui-e2e-trino.yml", "ui-e2e-swap-amd64.yml"),
    "packaging": ("build-dmg.yml", "build-duckdb-extensions.yml"),
}
#: What runs on the same commit each night and holds no release, by lane: shown in the night's
#: table, its reds fixed like any lane's. The compiled build (REQ-2242, REQ-2404) is here while the
#: product ships plain sqlglot.
NIGHTLY_REPORTED: dict[str, tuple[str, ...]] = {
    "compiled build": ("compiled-build.yml",),
}
_GREEN = "completed success "
#: The repository the cut runs in: its history decides which commits an accepted run covers.
ROOT = Path(__file__).resolve().parents[1]
#: Each code commit of a release since its suites last ran, mapped to the targeted runs that
#: proved it: ``{"commits": {<sha>: {"tested_sha": <sha>, "runs": [<id>...], "reason": <text>}}}``.
ACCEPTS_PATH = ".github/release-gate-accepts.json"
#: A requirement id: a published page never names one (test_no_requirement_ids_in_docs.py).
_REQUIREMENT_ID = re.compile(r"REQ-\d+")
#: The branches a release's suites may have run on (REQ-1989): its own and the release it was
#: started from.
RELEASE_PREFIX = "release/"
#: The cut's own notes commit writes releaseNotes.json beside CHANGELOG.md; a re-cut must not
#: count the previous cut's notes as code (513 re-cut refused on 3fdfbc681b, 2026-11-27).
_DOC_FILES = ("mkdocs.yml", "provisa-ui/src/generated/releaseNotes.json")
_JQ = '.[0] // {} | "\\(.status // "never run") \\(.conclusion // "") \\(.url // "")"'


#: The images a published release's tag must name in the registry: the cloud node pins
#: PROVISA_ENGINE_IMAGE and PROVISA_ZAYCHIK_IMAGE to it (scripts/cloud-node-lib.sh).
VERSION_IMAGES = (
    "ghcr.io/simpleishard-llc/provisa-trino-engine",
    "ghcr.io/simpleishard-llc/provisa-zaychik",
)
#: The one check of whether an image tag is in the registry, the one the release's pushes run.
_PUBLISHED_IMAGE = ROOT / "scripts" / "ci" / "published_image.sh"


class LookupFailed(Exception):
    pass


def is_alpha(version: str) -> bool:
    return "-alpha." in version


def gates(version: str) -> tuple[str, ...]:
    """The workflows ``version`` is gated on. requirements-ci is out of an alpha's: it is red on
    requirements that lack a unit test, which is no defect of the alpha being shipped."""
    if is_alpha(version):
        return _CORE + _FULL_SUITES
    return _CORE + _FULL_SUITES + ("requirements-ci.yml",)


def _on_branch(branch: str | None) -> list[str]:
    """The ``gh run list`` filter for ``branch``; None is any ref (a branch or a tag)."""
    return [] if branch is None else ["--branch", branch]


def run_state(workflow: str, branch: str | None, sha: str) -> str:
    """``<status> <conclusion> <url>`` of the workflow's latest run on this commit of the branch,
    or of any ref when ``branch`` is None."""
    done = subprocess.run(  # nosec B603 B607 - fixed gh argv, no shell
        [
            "gh",
            "run",
            "list",
            "--workflow",
            workflow,
            *_on_branch(branch),
            "--commit",
            sha,
            "--limit",
            "1",
            "--json",
            "status,conclusion,url",
            "--jq",
            _JQ,
        ],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise LookupFailed(f"gh run list --workflow {workflow}: {done.stderr.strip()}")
    return done.stdout.strip()


def _gh_json(argv: list[str]) -> object:
    done = subprocess.run(argv, capture_output=True, text=True)  # nosec B603 B607 - fixed gh argv
    if done.returncode != 0:
        raise LookupFailed(f"{' '.join(argv[:3])}: {done.stderr.strip()}")
    return json.loads(done.stdout)


def successful_runs(workflow: str, branch: str | None, commit: str | None = None) -> list[dict]:
    """The workflow's newest hundred successful runs on the branch (any ref when None), only on
    ``commit`` when given, newest first."""
    runs = _gh_json(
        [
            "gh",
            "run",
            "list",
            "--workflow",
            workflow,
            *_on_branch(branch),
            *([] if commit is None else ["--commit", commit]),
            "--status",
            "success",
            "--limit",
            "100",
            "--json",
            "databaseId,headSha,headBranch,url",
        ]
    )
    assert isinstance(runs, list)
    return runs


def run_view(run_id: int) -> dict:
    view = _gh_json(
        ["gh", "run", "view", str(run_id), "--json", "status,conclusion,headSha,url,workflowName"]
    )
    assert isinstance(view, dict)
    return view


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )
    if done.returncode != 0:
        raise LookupFailed(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def _is_ancestor(repo: Path, ancestor: str, sha: str) -> bool:
    """Whether ``ancestor`` is in ``sha``'s history. The cut checks out the whole history, so a
    commit this checkout lacks (a run on a commit since rewritten away) is in no history of it."""
    known = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
        ["git", "-C", str(repo), "cat-file", "-e", f"{ancestor}^{{commit}}"], capture_output=True
    )
    if known.returncode != 0:
        return False
    done = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, sha],
        capture_output=True,
        text=True,
    )
    if done.returncode not in (0, 1):
        raise LookupFailed(f"git merge-base --is-ancestor {ancestor} {sha}: {done.stderr.strip()}")
    return done.returncode == 0


def _tree(repo: Path, commit: str) -> str | None:
    """The git tree of ``commit``; None for a commit this checkout lacks (a run on a commit of a
    deleted branch, or since rewritten away), whose code cannot be compared."""
    done = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{commit}^{{tree}}"],
        capture_output=True,
        text=True,
    )
    return done.stdout.strip() if done.returncode == 0 else None


def release_branches(repo: Path) -> list[str]:
    """Every ``release/*`` branch of the origin: the branches whose runs may prove a release."""
    heads = _git(repo, "ls-remote", "--heads", "origin", f"refs/heads/{RELEASE_PREFIX}*")
    names = [line.split("\t", 1)[1].removeprefix("refs/heads/") for line in heads.splitlines()]
    return [name for name in names if name.startswith(RELEASE_PREFIX)]


def load_accepts(repo: Path) -> dict[str, dict]:
    """The accepts record's commits. Each reason is pasted into the published release notes, and a
    published page never names a requirement id, so an entry whose reason names one is refused."""
    commits = json.loads((repo / ACCEPTS_PATH).read_text())["commits"]
    for commit, entry in commits.items():
        found = _REQUIREMENT_ID.search(entry["reason"])
        if found:
            raise ValueError(
                f"{ACCEPTS_PATH}: the reason of {commit} names {found.group(0)}; release notes"
                " publish it, so say it in plain terms without a requirement id"
            )
    return commits


def _is_doc(path: str) -> bool:
    return path.startswith("docs/") or path.endswith(".md") or path in _DOC_FILES


def _changed(repo: Path, commit: str) -> tuple[bool, list[str]]:
    """Whether ``commit`` is a merge, and the files it changes itself: a merge's combined diff,
    which is empty when it only brings in other commits."""
    parents = _git(repo, "rev-list", "--parents", "-n", "1", commit).split()[1:]
    if len(parents) > 1:
        return True, _git(repo, "show", "--cc", "--format=", "--name-only", commit).splitlines()
    files = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit)
    return False, files.splitlines()


def commit_cover(
    repo: Path, commit: str, accepts: dict[str, dict], views: dict[int, dict]
) -> tuple[bool, str]:
    """Whether ``commit`` needs no rerun of a suite that last ran before it, and why (or why not)."""
    merge, files = _changed(repo, commit)
    files = [f for f in files if f]
    if merge and not files:
        return True, "clean merge: the commits it brings in are judged one by one"
    if all(_is_doc(f) for f in files):
        return True, "documentation only"
    if all(_is_doc(f) or f == ACCEPTS_PATH for f in files):
        return True, f"changes only {ACCEPTS_PATH} (and documentation)"
    entry = accepts.get(commit)
    if entry is None:
        return False, f"changes code and is not listed in {ACCEPTS_PATH}"
    tested = entry["tested_sha"]
    if not entry["runs"]:
        return False, f"its {ACCEPTS_PATH} entry lists no runs"
    for run_id in entry["runs"]:
        if run_id not in views:
            views[run_id] = run_view(run_id)
        view = views[run_id]
        if (view["status"], view["conclusion"]) != ("completed", "success"):
            return False, f"targeted run {view['url']} is {view['status']} {view['conclusion']}"
        if view["headSha"] != tested:
            return (
                False,
                f"targeted run {view['url']} ran on {view['headSha'][:10]}, not {tested[:10]}",
            )
    ids = ", ".join(str(r) for r in entry["runs"])
    return True, f"targeted runs {ids} green on {tested[:10]}: {entry['reason']}"


def ancestor_run(
    repo: Path,
    workflow: str,
    branch: str,
    sha: str,
    accepts: dict[str, dict],
    views: dict[int, dict],
    tag: str,
) -> tuple[dict | None, str]:
    """A green run of ``workflow`` that proves ``sha``, with each later commit's reason; or None
    and why not. A run on any ref at a commit with ``sha``'s git tree is the same code and is taken
    first (REQ-1989, amended 2026-12-17). Otherwise the run at the nearest proper ancestor of
    ``sha``, on any ref (``branch``, another release branch, the version's ``tag``, or a fix
    branch whose commit the release merged), whose later commits all need no rerun: a commit in
    ``sha``'s history is this release's code wherever its run was started (REQ-1989, amended
    2026-12-18). On a tie the cut branch's own, then the newest, run is taken."""
    sources: list[str | None] = [
        branch,
        *(b for b in release_branches(repo) if b != branch),
        tag,
        None,
    ]
    tree = _tree(repo, sha)
    best: tuple[int, dict, str] | None = None
    distances: dict[str, int | None] = {}
    for source in sources:
        # On any ref, the commit itself is asked for too: the newest hundred runs may not hold it.
        runs = successful_runs(workflow, source)
        if source is None:
            runs = successful_runs(workflow, None, sha) + runs
        for run in runs:
            base = run["headSha"]
            if base not in distances:
                if _tree(repo, base) == tree:
                    distances[base] = 0
                elif base == sha or not _is_ancestor(repo, base, sha):
                    distances[base] = None
                else:
                    distances[base] = int(_git(repo, "rev-list", "--count", f"{base}..{sha}"))
            distance = distances[base]
            # A run at a commit outside sha's history proves nothing here. One on any ref at an
            # ancestor counts (REQ-1989, amended 2026-12-18): that commit is in this release.
            if distance is None:
                continue
            if best is None or distance < best[0]:
                best = (distance, run, source if source is not None else run["headBranch"])
    if best is None:
        where = ", ".join(s if s is not None else "any ref" for s in sources)
        return None, f"no green run on an ancestor of {sha[:10]} on {where}"
    distance, run, source = best
    base = run["headSha"]
    if distance == 0:
        same = [(base, f"the same code (git tree) as {sha[:10]}")]
        return {"url": run["url"], "sha": base, "branch": source, "commits": same}, ""
    covered = []
    for commit in _git(repo, "rev-list", "--reverse", f"{base}..{sha}").split():
        ok, why = commit_cover(repo, commit, accepts, views)
        if not ok:
            return (
                None,
                f"nearest green run {run['url']} is on {base[:10]} of {source}; {commit[:10]} {why}",
            )
        covered.append((commit, why))
    return {"url": run["url"], "sha": base, "branch": source, "commits": covered}, ""


def _dispatch_inputs(workflow: str, version: str) -> list[str]:
    """A packaging workflow is built for ``version`` and publishes nothing; no other takes input."""
    if workflow == "build-dmg.yml":
        return ["-f", f"version={version}", "-f", "publish=false"]
    if workflow == "build-duckdb-extensions.yml":
        return ["-f", "publish=false"]
    return []


def nightly_dispatches(version: str) -> list[list[str]]:
    """The ``gh`` argv starting each nightly lane's workflows on the pinned branch."""
    return [
        [
            "gh",
            "workflow",
            "run",
            workflow,
            "--ref",
            NIGHTLY_BRANCH,
            *_dispatch_inputs(workflow, version),
        ]
        for workflows in [*NIGHTLY_LANES.values(), *NIGHTLY_REPORTED.values()]
        for workflow in workflows
    ]


def dispatch_nightly(version: str) -> int:
    started = 0
    for argv in nightly_dispatches(version):
        done = subprocess.run(argv, capture_output=True, text=True)  # nosec B603 B607 - fixed gh argv
        if done.returncode != 0:
            print(f"::error::{' '.join(argv)}: {done.stderr.strip()}")
            return 1
        started += 1
    print(f"started {started} workflows on {NIGHTLY_BRANCH} for {version}")
    return 0


def nightly_ready(sha: str) -> tuple[bool, list[str]]:
    """Whether every lane of NIGHTLY_LANES is green on ``sha`` of the pinned branch, and a table
    of them and of NIGHTLY_REPORTED's."""
    rows = ["| lane | workflow | run |", "| --- | --- | --- |"]
    green = True
    for lane, workflows in NIGHTLY_LANES.items():
        for workflow in workflows:
            state = run_state(workflow, NIGHTLY_BRANCH, sha)
            green = green and state.startswith(_GREEN)
            rows.append(f"| {lane} | `{workflow}` | {state} |")
    for lane, workflows in NIGHTLY_REPORTED.items():
        for workflow in workflows:
            state = run_state(workflow, NIGHTLY_BRANCH, sha)
            rows.append(f"| {lane} (holds no release) | `{workflow}` | {state} |")
    return green, rows


def ready(sha: str) -> int:
    try:
        green, rows = nightly_ready(sha)
    except LookupFailed as failed:
        print(f"::error::{failed}")
        return 1
    if green:
        print(f"## Release-ready: {sha}\n\nEvery nightly lane is green on this main commit.\n")
    else:
        print(f"## Not release-ready: {sha}\n\nA nightly lane is not green on this commit.\n")
    print("\n".join(rows))
    return 0 if green else 1


def _listing(failures: list[tuple[str, str]], sha: str) -> str:
    lines = "".join(f"- `{workflow}`: {state}\n" for workflow, state in failures)
    return f"\n## Known failures\n\nThis alpha shipped with these not green on {sha}:\n\n{lines}"


def _accepted_listing(accepted: list[tuple[str, dict]], sha: str) -> str:
    lines = ""
    for workflow, found in accepted:
        lines += f"- `{workflow}`: {found['url']} on `{found['sha'][:10]}` of `{found['branch']}`\n"
        lines += "".join(f"  - `{c[:10]}`: {why}\n" for c, why in found["commits"])
    return (
        "\n## Runs accepted from an earlier commit\n\n"
        f"These last ran green on an earlier commit than {sha}, or on the same code from another"
        " run or ref; every commit since is covered:"
        f"\n\n{lines}"
    )


def image_present(ref: str) -> bool:
    """Whether ``ref`` (image:tag) is in the registry. Any answer but present or absent fails."""
    done = subprocess.run(  # nosec B603 B607 - fixed bash argv, no shell
        ["bash", str(_PUBLISHED_IMAGE), ref], capture_output=True, text=True
    )
    if done.returncode != 0:
        raise LookupFailed(f"{ref}: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout.startswith("present")


def published(version: str) -> int:
    """0 when ``version``'s release is out of draft and every image of VERSION_IMAGES has its tag."""
    try:
        release = _gh_json(["gh", "release", "view", version, "--json", "isDraft"])
        missing = [f"{image}:{version}" for image in VERSION_IMAGES]
        missing = [ref for ref in missing if not image_present(ref)]
    except LookupFailed as failed:
        print(f"::error::{failed}")
        return 1
    assert isinstance(release, dict)
    problems = [f"the image {ref} is not in the registry" for ref in missing]
    if release["isDraft"]:
        problems.insert(0, f"the release {version} is still a draft")
    for problem in problems:
        print(f"::error::{version} is not published: {problem}")
    if problems:
        return 1
    print(f"{version} is published, with {', '.join(VERSION_IMAGES)} at that tag")
    return 0


def _judge(
    version: str, branch: str, sha: str
) -> tuple[list[tuple[str, dict]], list[tuple[str, str]]]:
    """Each gated workflow green on ``sha``, accepted from an ancestor, or failed with why."""
    accepted: list[tuple[str, dict]] = []
    failures: list[tuple[str, str]] = []
    accepts: dict[str, dict] | None = None
    views: dict[int, dict] = {}
    for workflow in gates(version):
        state = run_state(workflow, None, sha)
        if state.startswith(_GREEN):
            continue
        if accepts is None:
            accepts = load_accepts(ROOT)
        found, why = ancestor_run(ROOT, workflow, branch, sha, accepts, views, version)
        if found is None:
            failures.append((workflow, f"{state}; {why}"))
        else:
            accepted.append((workflow, found))
    return accepted, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate a release on its runs.")
    parser.add_argument("--version", help="the release tag being cut, or the next one's number")
    parser.add_argument("--list", action="store_true", help="print the version's workflows")
    parser.add_argument("--branch", help="the release branch")
    parser.add_argument("--sha", help="the commit being cut")
    parser.add_argument(
        "--out", type=Path, help="where accepted runs and an alpha's failures are written"
    )
    parser.add_argument(
        "--nightly-dispatch", action="store_true", help="start the nightly lanes on main's pin"
    )
    parser.add_argument("--ready", action="store_true", help="every nightly lane green on --sha")
    parser.add_argument(
        "--published",
        action="store_true",
        help="the release is out of draft and its engine and zaychik images are in the registry",
    )
    parser.add_argument(
        "--strict", action="store_true", help="an alpha too needs every run green (a publish)"
    )
    args = parser.parse_args(argv)
    if args.ready:
        if not args.sha:
            parser.error("--ready needs --sha")
        return ready(args.sha)
    if not args.version:
        parser.error("--version is required unless --ready is given")
    if args.published:
        return published(args.version)
    if args.nightly_dispatch:
        return dispatch_nightly(args.version)
    if args.list:
        print("\n".join(gates(args.version)))
        return 0
    if not (args.branch and args.sha and args.out):
        parser.error("--branch, --sha and --out are required unless --list is given")
    try:
        accepted, failures = _judge(args.version, args.branch, args.sha)
    except LookupFailed as failed:
        print(f"::error::{failed}")
        return 1
    for workflow, found in accepted:
        print(
            f"::notice::{workflow} accepted from {found['url']} on {found['sha'][:10]}"
            f" of {found['branch']}"
        )
        for commit, why in found["commits"]:
            print(f"  {commit[:10]}: {why}")
    accepted_text = _accepted_listing(accepted, args.sha) if accepted else ""
    if not failures:
        if accepted:
            args.out.write_text(accepted_text)
        return 0
    where = f"on {args.branch} at {args.sha}"
    lenient = is_alpha(args.version) and not args.strict
    if lenient and all(workflow != _PACKAGING for workflow, _ in failures):
        for workflow, state in failures:
            print(f"::warning::{workflow} is not green {where}: {state}")
        args.out.write_text(accepted_text + _listing(failures, args.sha))
        return 0
    for workflow, state in failures:
        print(f"::error::{workflow} is not green {where}: {state}")
    print(
        f"A dry run is started from Actions -> Build Provisa Packages on {args.branch}, "
        f"version {args.version}, publish unchecked."
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
