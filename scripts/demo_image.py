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
    or a commit before it in this checkout's history, of those built from the demo as it is at SHA
    when there are any (:func:`newest_version`), is pulled into ``DIR/<name>/<version>``, and
    ``DIR/demo-image.json`` records the commit and each version (provisa.core.demo_image). A bundle
    built from a later commit, or from one outside that history (a dispatch on another branch), is
    never staged: code and its demos travel together. A published demo with no such bundle fails
    the staging, by name, and so does a bundle carrying views built under names this code does not
    read (:func:`misnamed_views`) or region view builds recorded with no completion time
    (:func:`untimed_builds`). A bundle built before the last change to its demo's directory is
    named on stderr; with ``--release``, as a release build stages, it fails the staging
    (:func:`changed_since`).

``stale --commit SHA``
    the published demos (every one under demo/named, offered by a tier or not) whose newest bundle
    at SHA is older than the demo, or that have none, one name a line: what demo-bundles.yml
    builds beside the demos a push changed, so a run that was cancelled or failed is made good by
    the next one (:func:`stale_demos`).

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
    a sandbox of every demo opened in the built demo image, on a fresh control plane: each
    template is imported at the tier's start, never prepared. The stores ``prepare`` left up are
    started again at other ports first, as a node's are, and each demo's tour is walked as the
    cloud deploy walks it (provisa/api/demo_walk.py): a template that kept the build's addresses
    fails here. Then every demo
    the regions tier offers, opened and read as that tier serves it: one node of the demo's visitor
    region, a PostgreSQL store per region, its template landed from its bundle's region seeds
    (``python -m provisa.api.demo_template_prepare open-regions``). Until 2026-12-13 those were
    staged and never opened, and retail's bundle, older than the replicas its tour reads, passed.

docker/demo.Dockerfile then copies DIR and TEMPLATES into the app image and verifies both there
(``python -m provisa.core.demo_image verify``, ``verify-templates``).

Usage: python scripts/demo_image.py stage --commit "$(git rev-parse HEAD)" --out dist/demo-image
       python scripts/demo_image.py prepare --staged dist/demo-image --image provisa/provisa:ci \
           --work dist/demo-prepare --out dist/demo-templates
"""

# Requirements: REQ-2006, REQ-1920

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import socket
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


def _check_history(commit: str) -> None:
    """Refuse a checkout in whose history a bundle's commit cannot be placed."""
    shallow = _git("rev-parse", "--is-shallow-repository")
    if shallow.returncode != 0 or shallow.stdout.strip() != "false":
        raise StageError(
            f"{_REPO} is a shallow clone: a bundle's commit cannot be placed in its history"
        )
    if _git("cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        raise StageError(f"{commit} is not a commit of {_REPO}")


def newest_version(name: str, commit: str, registry: bundles.Registry) -> str | None:
    """Of the versions of demo ``name`` published from ``commit`` or a commit before it, the newest
    built from the demo as it is at ``commit``, or the newest of them when none was; None when there
    is none at all. The last published is not always built from the newest demo: an older release
    publishes its own after main has published a changed one, and is then merged into ``commit``'s
    history (release 524's provisioning, run 53218546338)."""
    newest: str | None = None
    for version in reversed(registry.versions(name)):
        if not built_before(version, commit):
            continue
        if changed_since(version, name, commit) is None:
            return version
        if newest is None:
            newest = version
    return newest


def versions_for(names: list[str], commit: str, registry: bundles.Registry) -> dict[str, str]:
    """For each demo of ``names``, its version for ``commit`` (:func:`newest_version`). Refused by name when any demo has none."""
    _check_history(commit)
    chosen: dict[str, str] = {}
    missing: list[str] = []
    for name in names:
        version = newest_version(name, commit, registry)
        if version is None:
            missing.append(name)
        else:
            chosen[name] = version
    if missing:
        raise StageError(f"no bundle built at or before {commit} for: {', '.join(missing)}")
    return chosen


def changed_since(version: str, name: str, commit: str) -> str | None:
    """The last commit that changed demo ``name``'s directory at ``commit``, when bundle
    ``version`` was built without that change; None when it was built from the demo as it is
    there."""
    built = version.rpartition("-")[2]
    home = f"demo/named/{name}"
    same = _git("diff", "--quiet", built, commit, "--", home)
    if same.returncode == 0:
        return None
    if same.returncode != 1:
        raise StageError(f"git diff {built} {commit} -- {home}: {same.stderr.strip()}")
    last = _git("log", "-1", "--format=%h (%cs)", "--abbrev=9", commit, "--", home)
    if last.returncode != 0:
        raise StageError(f"git log {commit} -- {home}: {last.stderr.strip()}")
    return last.stdout.strip()


def stale_demos(commit: str, registry: bundles.Registry, named: Path = _NAMED) -> list[str]:
    """The published demos of ``named`` whose bundle must be built at ``commit``: the newest one
    published at or before it is older than the demo's last change, or there is none. Each is
    named on stderr with why."""
    _check_history(commit)
    stale: list[str] = []
    for spec in sorted(named.glob("*/demo.yaml")):
        if (yaml.safe_load(spec.read_text()) or {}).get("published") is not True:
            continue
        name = spec.parent.name
        version = newest_version(name, commit, registry)
        if version is None:
            why = "no bundle"
        elif (change := changed_since(version, name, commit)) is not None:
            why = f"{version} is older than its last change, {change}"
        else:
            continue
        print(f"demo {name}: {why}", file=sys.stderr)
        stale.append(name)
    return stale


def misnamed_views(home: Path) -> str | None:
    """Why the views the bundle unpacked at ``home`` carries built are not the ones its
    configuration names, or None: a bitemporal view's history (``seeded/views.json``) and the views
    each region of a regions demo keeps (``seeded/regions/<region>/record.json``) are found by the
    name their stored table has (view_table_name). A bundle built before that name last changed
    would start the history again and leave a region's views unread, saying nothing."""
    from provisa.api.demo_region_seed import REGIONS_DIR
    from provisa.api.demo_replicas import SEED_DIR, views_seed_paths
    from provisa.core.config_loader import read_config_with_includes
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.replica_address import view_table_name

    _store, history = views_seed_paths(home)
    regions = sorted((home / SEED_DIR / REGIONS_DIR).glob("*/record.json"))
    if not history.exists() and not regions:
        return None  # it carries no view built: each is built when its template is prepared
    built = [
        table
        for table in read_config_with_includes(home / "config.yaml").get("tables") or []
        if table["source_id"] == DERIVED_SOURCE_ID and table.get("materialize")
    ]

    def named(tables: list[dict]) -> set[str]:
        return {view_table_name(t["schema"], t["table"]) for t in tables}

    carried = [(record, "views", record.parent.name) for record in regions]
    if history.exists():
        carried.append((history, "tables", None))
    for record, listed, region in carried:
        wanted = named(
            [t for t in built if t.get("region") == region]
            if region is not None
            else [t for t in built if t.get("business_key")]
        )
        held = set(json.loads(record.read_text())[listed])
        if held != wanted:
            return (
                f"{record.relative_to(home)} carries the views {sorted(held)}, and its "
                f"configuration's are stored as {sorted(wanted)}"
            )
    return None


def untimed_builds(home: Path) -> str | None:
    """Why the view builds the bundle unpacked at ``home`` records in a region seed
    (``seeded/regions/<region>/record.json``) cannot be read, or None: each one built names when it
    completed (REQ-1920), which a read of the view from another region names; a bundle built before
    the record held that time would have every such read refused once it is landed
    (demo_region_seed.require_build_times)."""
    from provisa.api.demo_region_seed import REGIONS_DIR, builds_without_completion
    from provisa.api.demo_replicas import SEED_DIR

    for record in sorted((home / SEED_DIR / REGIONS_DIR).glob("*/record.json")):
        untimed = builds_without_completion(json.loads(record.read_text())["builds"])
        if untimed:
            return (
                f"{record.relative_to(home)} records builds with no completion time: "
                f"{', '.join(untimed)}"
            )
    return None


def stage(
    names: list[str],
    commit: str,
    out: Path,
    registry: bundles.Registry,
    release: bool = False,
) -> StagedDemos:
    """Pull the bundle of each demo of ``names`` built for ``commit`` into ``out``, a new
    directory, and record them. ``release``: refuse a bundle older than its demo's last change;
    main's build only names it, its own bundle being published some time after the change lands."""
    if out.exists():
        raise StageError(f"{out} exists; the demo image is staged into a new directory")
    chosen = versions_for(names, commit, registry)
    stale = [
        f"{name} {version}: its demo last changed in {change}"
        for name, version in chosen.items()
        if (change := changed_since(version, name, commit)) is not None
    ]
    if stale and release:
        raise StageError(
            "these bundles must be built again (demo-bundles.yml), they are older than their "
            f"demos: {'; '.join(stale)}"
        )
    for old_bundle in stale:
        print(f"older than its demo: {old_bundle}", file=sys.stderr)
    out.mkdir(parents=True)
    old = []
    for name, version in chosen.items():
        target = out / name / version
        target.parent.mkdir()
        registry.pull(name, version, target, bundles.running_provisa())
        for why in (misnamed_views(target), untimed_builds(target)):
            if why is not None:
                old.append(f"{name} {version}: {why}")
        print(f"demo {name}: staged {version}")
    if old:
        raise StageError(
            "these bundles must be built again (demo-bundles.yml), the views they carry cannot be "
            f"read: {'; '.join(old)}"
        )
    staged = StagedDemos(commit, chosen)
    staged.write(out)
    return staged


#: The sandbox tier's list: the demos whose templates the demo image carries prepared. The
#: regions tier's templates are its regions' seeds, prepared on the tier (demo_templates.from_image).
SANDBOX_TIER_LIST = TIER_LISTS[0]
#: The regions tier's list (REQ-2068): opened in the demo image as that tier serves them.
REGIONS_TIER_LIST = TIER_LISTS[1]
#: The shared demo stores' compose file, as the node runs it.
_SHARED = _REPO / "packaging" / "linux" / "demo-stores" / "docker-compose.shared.yml"
#: The shared instances' compose project on the host that builds the image.
PREPARE_PROJECT = "provisa-demo-prepare"
#: A variable a demo's config.yaml reads: ${env:NAME} or ${env:NAME:-default}.
_CONFIG_VAR = re.compile(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)")


def prepared_demos(staged: StagedDemos, listed: Path = SANDBOX_TIER_LIST) -> list[str]:
    """The demos of ``staged`` the tier of ``listed`` offers, in its list's order: the sandbox
    tier's, whose templates are prepared for the image, unless told otherwise. One it offers that
    was not staged is refused by name."""
    offered = offered_demos((listed,))
    missing = [name for name in offered if name not in staged.demos]
    if missing:
        raise StageError(f"{listed.name} offers demos not staged: {', '.join(missing)}")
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


def start_stores(bundles: Path) -> dict[str, str]:
    """Start the stores of every demo staged in ``bundles`` on this host, each at a port docker
    picks, and write each bundle's stores.env (demo_stores.py up-all); the environment it ran
    with. Data loaded by an earlier start is kept."""
    from provisa.core.port_lease import lease_ports

    stores_env = {
        **os.environ,
        "DEMO_BUNDLES_DIR": str(bundles),
        "DEMO_STORES_PROJECT": PREPARE_PROJECT,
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
    return stores_env


def store_ports(bundles: Path, staged: StagedDemos) -> dict[str, int]:
    """Each published port of the staged demos' stores, by ``<demo>.<variable>`` of its
    stores.env. A demo that runs no stores has none."""
    from provisa.core.demo_bundles import stores_env

    return {
        f"{name}.{variable}": int(value)
        for name, version in staged.demos.items()
        for variable, value in stores_env(bundles / name / version).items()
        if variable.endswith("_PORT")
    }


def store_projects(staged: StagedDemos) -> list[str]:
    """The compose projects the staged demos' stores run in: the shared instances', and each
    demo's own services' (demo_stores.py)."""
    return [PREPARE_PROJECT, *(f"provisa-demo-{n}-{v}" for n, v in staged.demos.items())]


def move_stores(bundles: Path, staged: StagedDemos) -> None:
    """Stop the stores :func:`start_stores` left up and start them again, every one at another
    port, their data kept: what a template prepared on them meets on a node. Their old ports are
    held while they start, so docker gives none of them out again. Refused by name when a store is
    where it was."""
    before = store_ports(bundles, staged)
    running = [
        cid
        for project in store_projects(staged)
        for cid in subprocess.run(
            ["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
    ]
    if running:
        subprocess.run(["docker", "stop", *running], check=True, stdout=subprocess.DEVNULL)
    with contextlib.ExitStack() as held:
        for port in sorted(set(before.values())):
            holder = held.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            holder.bind(("127.0.0.1", port))
        start_stores(bundles)
    after = store_ports(bundles, staged)
    still = sorted(name for name, port in after.items() if port in set(before.values()))
    if still:
        raise StageError(f"stores started again at a port they had before: {', '.join(still)}")


def prepare(staged_dir: Path, image: str, work: Path, out: Path, timeout: float) -> list[str]:
    """Prepare and export every template the sandbox tier serves from the bundles staged in
    ``staged_dir`` (module docstring); the demos exported into ``out``."""
    if out.exists():
        raise StageError(f"{out} exists; the templates are exported into a new directory")
    if work.exists():
        raise StageError(f"{work} exists; the templates are prepared in a new directory")
    staged = StagedDemos.read(staged_dir)
    demos = prepared_demos(staged)
    bundles = work / "data" / "demo-bundles"
    shutil.copytree(staged_dir, bundles)
    stores_env = start_stores(bundles)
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
    # The image's runtime-deps cache is root's, staged at build time (Dockerfile), and is read
    # only: an org's code bundles are installed in the org's own folder under /work (REQ-2323),
    # and the code runtimes a host runs with are staged by the image's build
    # (provisa.runtime_deps.stage_code_runtimes).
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


def open_every_demo(
    prepared_work: Path, image: str, work: Path, timeout: float, only: list[str] | None = None
) -> list[str]:
    """Open a sandbox of every demo the demo image ``image`` prepared, in the image, on a fresh
    control plane and data directory, and read its stores there. Refused by name when any demo does
    not open, or a read of it is not answered. ``only``: these alone, in this order, one named more
    than once opened as often; one the image does not hold is refused by name.

    The stores ``prepare`` left up are first moved, each to another port (:func:`move_stores`), as
    a node's are never where the build's were. Opened on the build's own, at the ports its
    stores.env gave, a template holding the build's addresses opened here and refused every read on
    the node that imported it (cloud.provisa.dev, 2026-12-12): the same machine and the same ports
    are the one place those addresses are right."""
    if work.exists():
        raise StageError(f"{work} exists; the demos are opened in a new directory")
    bundles = prepared_work / "data" / "demo-bundles"
    staged = StagedDemos.read(bundles)
    tiers = {
        "open": prepared_demos(staged),
        "open-regions": prepared_demos(staged, REGIONS_TIER_LIST),
    }
    if only is not None:
        held = {name for demos in tiers.values() for name in demos}
        if unknown := sorted(set(only) - held):
            raise StageError(f"the image holds no demo {', '.join(unknown)}")
        tiers = {
            command: chosen
            for command, demos in tiers.items()
            if (chosen := [name for name in only if name in demos])
        }
    move_stores(bundles, staged)
    shutil.copytree(bundles, work / "data" / "demo-bundles")
    (work / "home").mkdir()
    refused = []
    # Each tier is opened whatever the other did: one run names every demo that does not open.
    for command, demos in tiers.items():
        done = _in_image(image, work, _config_vars(bundles, staged, demos), command, demos, timeout)
        if done != 0:
            refused.append(f"{command}: {done}")
    if refused:
        raise StageError(f"the demos did not all open in {image} ({', '.join(refused)})")
    return [name for demos in tiers.values() for name in demos]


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
    s.add_argument(
        "--release", action="store_true", help="refuse a bundle older than its demo's last change"
    )
    d = sub.add_parser("stale", help="name the published demos whose bundle must be built")
    d.add_argument("--commit", required=True)
    d.add_argument(
        "--registry", default=os.environ.get("PROVISA_DEMO_REGISTRY", bundles.PUBLISHED_AT)
    )
    p = sub.add_parser("prepare", help="prepare and export every template for the demo image")
    p.add_argument("--staged", type=Path, required=True)
    p.add_argument("--image", required=True, help="the app image the demo image is built from")
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--timeout",
        type=float,
        # The slowest single template of release run 51239177390 took 10 minutes to build.
        default=900.0,
        help="the longest the preparation goes, in seconds, with no template changing state",
    )
    o = sub.add_parser("open", help="open a sandbox of every demo in the built demo image")
    o.add_argument("--prepared-work", type=Path, required=True, help="prepare's --work")
    o.add_argument("--image", required=True, help="the demo image")
    o.add_argument("--work", type=Path, required=True)
    o.add_argument("--timeout", type=float, default=900.0)
    o.add_argument(
        "--demos",
        type=lambda said: [name for name in said.split(",") if name] or None,
        help="open these alone, comma-separated (every demo when empty or not given)",
    )
    args = parser.parse_args(argv)
    if args.command == "open":
        try:
            demos = open_every_demo(
                args.prepared_work, args.image, args.work, args.timeout, args.demos
            )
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
    if args.command == "stale":
        try:
            names = stale_demos(args.commit, bundles.Registry(args.registry))
        except (StageError, bundles.BundleError) as refused:
            print(f"ERROR: {refused}", file=sys.stderr)
            return 2
        for name in names:
            print(name)
        return 0
    try:
        registry = bundles.Registry(args.registry)
        staged = stage(offered_demos(), args.commit, args.out, registry, args.release)
    except (StageError, bundles.BundleError) as refused:
        print(f"ERROR: {refused}", file=sys.stderr)
        return 2
    print(f"staged {len(staged.demos)} demos of {staged.commit} into {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
