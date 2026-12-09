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

``prepare --staged DIR --image APP_IMAGE --work WORK --out TEMPLATES``
    every demo template the sandbox tier serves prepared and exported (REQ-2006, HOW THE DEMO
    IMAGE IS PREPARED): the staged bundles are copied into ``WORK/data/demo-bundles``, their stores
    started here from them (scripts/demo_stores.py up-all, at their published ports on this host),
    and the app image the demo image is built from prepares each template against a throwaway
    control plane and exports it (``python -m provisa.api.demo_template_prepare``), so the code
    that imports a template is the code that made it. A store that does not start, or a template
    that fails to prepare, fails the job by name, and the image with it. The exports land in
    ``TEMPLATES/<demo>``.

``open --prepared-work WORK --image DEMO_IMAGE --work OPEN``
    a sandbox of every demo opened in the built demo image, on a fresh control plane, reading the
    stores ``prepare`` left up: each template is imported at the tier's start, never prepared.

docker/demo.Dockerfile then copies DIR and TEMPLATES into the app image and verifies both there
(``python -m provisa.core.demo_image verify``, ``verify-templates``).

Usage: python scripts/demo_image.py stage --commit "$(git rev-parse HEAD)" --out dist/demo-image
       python scripts/demo_image.py prepare --staged dist/demo-image --image provisa/provisa:ci \
           --work dist/demo-prepare --out dist/demo-templates
"""

# Requirements: REQ-2006

from __future__ import annotations

import argparse
import os
import re
import shutil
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


#: The sandbox tier's list: the demos whose templates the demo image carries prepared. The
#: regions tier's templates are its regions' seeds, prepared on the tier (demo_templates.from_image).
SANDBOX_TIER_LIST = TIER_LISTS[0]
#: Where the app image's tier installs a code source's bundle: ``code-bundles`` under the image's
#: runtime-deps cache (Dockerfile ENV PROVISA_RUNTIME_DEPS_CACHE; codesource.install.install_root).
IMAGE_CODE_BUNDLES = "/opt/provisa/runtime-deps/code-bundles"
#: The shared demo stores' compose file, as the node runs it.
_SHARED = _REPO / "packaging" / "linux" / "demo-stores" / "docker-compose.shared.yml"
#: A variable a demo's config.yaml reads: ${env:NAME} or ${env:NAME:-default}.
_CONFIG_VAR = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)")


def prepared_demos(staged: StagedDemos, listed: Path = SANDBOX_TIER_LIST) -> list[str]:
    """The demos of ``staged`` whose templates are prepared for the image: each the sandbox tier
    offers, in its list's order. One it offers that was not staged is refused by name."""
    offered = offered_demos((listed,))
    missing = [name for name in offered if name not in staged.demos]
    if missing:
        raise StageError(f"the sandbox tier offers demos not staged: {', '.join(missing)}")
    return offered


def _config_vars(bundles: Path, staged: StagedDemos, demos: list[str]) -> list[str]:
    """The variables the demos' configurations read that this process holds -- a live source's
    account key -- handed on to the preparing tier: its environment is otherwise the image's."""
    names: set[str] = set()
    for name in demos:
        names |= set(
            _CONFIG_VAR.findall((bundles / name / staged.demos[name] / "config.yaml").read_text())
        )
    return sorted(name for name in names if name in os.environ)


def prepare(staged_dir: Path, image: str, work: Path, out: Path, timeout: float) -> list[str]:
    """Prepare and export every template the sandbox tier serves from the bundles staged in
    ``staged_dir`` (module docstring); the demos exported into ``out``."""
    from provisa.core.port_lease import lease_ports

    if out.exists():
        raise StageError(f"{out} exists; the templates are exported into a new directory")
    if work.exists():
        raise StageError(f"{work} exists; the templates are prepared in a new directory")
    staged = StagedDemos.read(staged_dir)
    demos = prepared_demos(staged)
    bundles = work / "data" / "demo-bundles"
    shutil.copytree(staged_dir, bundles)
    stores_env = {
        **os.environ,
        "DEMO_BUNDLES_DIR": str(bundles),
        "DEMO_STORES_PROJECT": "provisa-demo-prepare",
        "DEMO_STORES_SHARED": str(_SHARED),
        "DEMO_STORES_KAFKA_PORT": str(lease_ports(1)[0]),
        # The preparing tier runs on this host's network: stores at their published ports.
        "DEMO_STORES_NETWORK": "",
    }
    up = subprocess.run(
        [sys.executable, str(_REPO / "scripts" / "demo_stores.py"), "up-all"],
        env=stores_env,
        check=False,
    )
    if up.returncode != 0:
        raise StageError(
            f"the demo stores did not all start (demo_stores.py up-all: {up.returncode})"
        )
    (work / "home").mkdir()
    done = _in_image(
        image,
        work,
        _config_vars(bundles, staged, demos),
        "prepare",
        demos,
        timeout,
        "--out",
        "/work/templates",
    )
    if done != 0:
        print(stores_report(stores_env), file=sys.stderr, flush=True)
        raise StageError(f"the templates were not all prepared in {image} ({done})")
    shutil.move(str(work / "templates"), str(out))
    return demos


#: How much of the shared Kafka's own log a failed preparation shows.
_KAFKA_LOG_TAIL = "300"


def stores_report(stores_env: dict[str, str]) -> str:
    """What the stores a failed preparation read were doing when it failed (REQ-2006): every
    container and its state, this host's memory, the shared Kafka's own log, and the end offsets
    it answers now from inside its container. Each command's own output is shown as it came,
    its exit code with it."""
    shared = [
        "docker",
        "compose",
        "-p",
        stores_env["DEMO_STORES_PROJECT"],
        "-f",
        stores_env["DEMO_STORES_SHARED"],
    ]
    commands = (
        ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Status}}"],
        ["free", "-m"],
        ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"],
        # By its container's name: compose would interpolate every service's variables first.
        [
            "docker",
            "logs",
            "--tail",
            _KAFKA_LOG_TAIL,
            f"{stores_env['DEMO_STORES_PROJECT']}-kafka-1",
        ],
        [
            *shared,
            "exec",
            "-T",
            "kafka",
            "kafka-get-offsets",
            "--bootstrap-server",
            "localhost:9092",
        ],
    )
    parts = []
    for cmd in commands:
        done = subprocess.run(cmd, env=stores_env, capture_output=True, text=True, check=False)
        parts.append(f"$ {' '.join(cmd)}  (exit {done.returncode})\n{done.stdout}{done.stderr}")
    return "the demo stores when the preparation failed:\n" + "\n".join(parts)


def _in_image(
    image: str,
    work: Path,
    passed: list[str],
    command: str,
    demos: list[str],
    timeout: float,
    *extra: str,
) -> int:
    """Run ``provisa.api.demo_template_prepare <command>`` in ``image`` on this host's network,
    ``work`` mounted as /work, handing on the variables ``passed``; its exit code."""
    # Mount the host's /etc/passwd and /etc/group so the current uid resolves to a name inside
    # the container.  PostgreSQL's initdb calls getpwuid(geteuid()) and exits non-zero when the
    # uid has no entry; on a Linux CI runner the container's slim image has no entry for the
    # runner's uid (typically 1001), causing the control-plane start to fail silently.
    # The image's runtime-deps cache is root's, staged at build time (Dockerfile); run as this uid,
    # the tier cannot install a code source's bundle into it (worldcup's Python source:
    # PermissionError on .../code-bundles). A node mounts a cache it can write there; this run
    # mounts its own code-bundles directory over that one subdirectory, leaving the staged
    # connector bundles and extensions as the image holds them. The code runtimes a host runs with
    # (<cache>/code: pyarrow, node, apache-arrow, typescript) are not mounted over: the image's build
    # stages them (provisa.runtime_deps.stage_code_runtimes), and the shipped image runs with them.
    code_bundles = work / "code-bundles"
    code_bundles.mkdir(exist_ok=True)
    return subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "host",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-e",
            "HOME=/work/home",
            *(arg for name in passed for arg in ("-e", name)),
            "-v",
            "/etc/passwd:/etc/passwd:ro",
            "-v",
            "/etc/group:/etc/group:ro",
            "-v",
            f"{work.resolve()}:/work",
            "-v",
            f"{(_REPO / 'db' / 'init.sql').resolve()}:/init.sql:ro",
            # REQ-2387: the source login control_plane_pg start applies from beside the init file.
            "-v",
            f"{(_REPO / 'db' / 'source_login.sql').resolve()}:/source_login.sql:ro",
            "-v",
            f"{code_bundles.resolve()}:{IMAGE_CODE_BUNDLES}",
            image,
            "python",
            "-m",
            "provisa.api.demo_template_prepare",
            command,
            "/work",
            "--demos",
            ",".join(demos),
            "--init-sql",
            "/init.sql",
            "--timeout",
            str(timeout),
            *extra,
        ],
        check=False,
    ).returncode


def open_every_demo(prepared_work: Path, image: str, work: Path, timeout: float) -> list[str]:
    """Open a sandbox of every demo the demo image ``image`` prepared, in the image, on a fresh
    control plane and data directory, reading the stores ``prepare`` left up from
    ``prepared_work``'s bundles (their stores.env). Refused by name when any demo does not open."""
    if work.exists():
        raise StageError(f"{work} exists; the demos are opened in a new directory")
    bundles = prepared_work / "data" / "demo-bundles"
    staged = StagedDemos.read(bundles)
    demos = prepared_demos(staged)
    shutil.copytree(bundles, work / "data" / "demo-bundles")
    (work / "home").mkdir()
    done = _in_image(image, work, _config_vars(bundles, staged, demos), "open", demos, timeout)
    if done != 0:
        raise StageError(f"the demos did not all open in {image} ({done})")
    return demos


_DESCRIPTION = "Stage, prepare and open the demo image (REQ-2006)."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("stage", help="pull the bundles of a commit's build into a directory")
    s.add_argument("--commit", required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument(
        "--registry", default=os.environ.get("PROVISA_DEMO_REGISTRY", bundles.PUBLISHED_AT)
    )
    p = sub.add_parser("prepare", help="prepare and export every template for the demo image")
    p.add_argument("--staged", type=Path, required=True)
    p.add_argument("--image", required=True, help="the app image the demo image is built from")
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--timeout", type=float, default=3600.0)
    o = sub.add_parser("open", help="open a sandbox of every demo in the built demo image")
    o.add_argument("--prepared-work", type=Path, required=True, help="prepare's --work")
    o.add_argument("--image", required=True, help="the demo image")
    o.add_argument("--work", type=Path, required=True)
    o.add_argument("--timeout", type=float, default=900.0)
    args = parser.parse_args(argv)
    if args.command == "open":
        try:
            demos = open_every_demo(args.prepared_work, args.image, args.work, args.timeout)
        except StageError as refused:
            print(f"ERROR: {refused}", file=sys.stderr)
            return 2
        print(f"opened all {len(demos)} demos in {args.image}")
        return 0
    if args.command == "prepare":
        try:
            demos = prepare(args.staged, args.image, args.work, args.out, args.timeout)
        except StageError as refused:
            print(f"ERROR: {refused}", file=sys.stderr)
            return 2
        print(f"prepared {len(demos)} templates into {args.out}")
        return 0
    try:
        staged = stage(offered_demos(), args.commit, args.out, bundles.Registry(args.registry))
    except (StageError, bundles.BundleError) as refused:
        print(f"ERROR: {refused}", file=sys.stderr)
        return 2
    print(f"staged {len(staged.demos)} demos of {staged.commit} into {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
