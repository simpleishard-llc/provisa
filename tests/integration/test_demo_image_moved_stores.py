# Copyright (c) 2026 Kenneth Stott
# Canary: c7d40e19-25fb-4a63-b8c1-90ef3b6a7d52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: demos that read their stores live, prepared on one machine's ports and opened on another's
(REQ-2006).

The ``test`` instance: what the demo image's build does (scripts/demo_image.py), with this checkout
in place of the image. The stores of the demos start here, each at a port docker picks; their
templates are prepared on them and exported; the stores start again at other ports, as
a node's are never where the build's were; a tier running the exported templates imports them and
a visitor opens each demo and reads what its tour and its example queries read. On
cloud.provisa.dev (2026-12-12) every such read answered 403: the imported sources still named the
build's port.

A demo of each kind of source whose replicas a template carries is among them: the 520 demo image's
export refused reviews, its first with a Neo4j replica (run 51260289266).

Storefront is opened several times over: its order history reads its shipping service, a dev-mode
code source the engine attaches through a sidecar, which no visitor of image run 49051809612 could
read. As in the image, Provisa runs from its source tree and is installed in no site-packages
(:func:`_image_python`)."""

# Requirements: REQ-2006, REQ-2267

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from provisa.core import demo_bundles
from provisa.core.demo_image import TEMPLATES_ENV, StagedDemos

pytestmark = [
    pytest.mark.integration,
    pytest.mark.local_platform,
    # Up to four bundles built, their templates prepared and six sandboxes opened, one after another.
    pytest.mark.timeout(3600),
]

_REPO = Path(__file__).resolve().parents[2]
_COMMIT = "1" * 40
#: The line a traceback ends with, which names the exception and says why.
_RAISED = re.compile(r"[\w.]*(Error|Exception|Refused|Moved)\b.*: ")
#: What the visitors open, in turn: each opens a sandbox of its own. Between them their replicas are
#: read from PostgreSQL, MongoDB, Elasticsearch, Neo4j and OpenAPI sources; and from SPARQL,
#: Salesforce, ServiceNow, cloud operations and code sources.
_OPENED = {
    "stores": (
        "affirmation",
        "agentdata",
        "reviews",
        "storefront",
        "storefront",
        "storefront",
    ),
    "services": ("groupexposure", "hasuramigration", "cloudpolicy"),
}


def _stager():
    spec = importlib.util.spec_from_file_location(
        "demo_image_script", _REPO / "scripts" / "demo_image.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _image_python(work: Path) -> str:
    """An interpreter as the image's is: every package of this one but Provisa, which only a
    process started in its source tree (the image's /app, this checkout) can import."""
    import duckdb

    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(work)], check=True)
    (packages,) = work.glob("lib/python*/site-packages")
    # A directory named here is read for its modules, not for the .pth files an editable install
    # of Provisa leaves in it; the projects beside it, which the image installs, are named too.
    beside = ("vendor/buenavista", "provisa-notebook", "provisa-client")
    installed = [Path(duckdb.__file__).parents[1], *(_REPO / name for name in beside)]
    (packages / "image.pth").write_text("".join(f"{path}\n" for path in installed))
    python = str(work / "bin" / "python")
    found = subprocess.run(
        [python, "-c", "import buenavista.core, duckdb, provisa_notebook, provisa"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "No module named 'provisa'" in found.stderr, found.stderr
    return python


def _stage(root: Path, built: Path, demos: tuple[str, ...]) -> StagedDemos:
    """The demos as the demo image holds them: each one's bundle, built from this checkout as
    demo-bundles.yml builds it, its stores' data dumped in it, unpacked as the staging does. The
    steps of a tour that ask Polly are left out: a build answers them through a hosted model, and
    they read nothing when the demo is opened."""
    named = built / "named"
    versions = {}
    for name in demos:
        demo = shutil.copytree(_REPO / "demo" / "named" / name, named / name)
        tour = yaml.safe_load((demo / "tour.yaml").read_text())
        tour["steps"] = [step for step in tour["steps"] if "polly" not in step]
        (demo / "tour.yaml").write_text(yaml.safe_dump(tour, sort_keys=False))
        done = subprocess.run(
            [
                sys.executable,
                str(_REPO / "scripts" / "demo_bundle.py"),
                "build",
                name,
                "--named-dir",
                str(named),
                "--out",
                str(built),
                "--timeout",
                "900",
            ],
            capture_output=True,
            text=True,
            timeout=1500,
            check=False,
        )
        print(done.stdout[-3000:])
        assert done.returncode == 0, f"{name}: {done.stderr[-6000:]}"
        (bundle,) = built.glob(f"{name}-*.tar.gz")
        versions[name] = bundle.name.removeprefix(f"{name}-").removesuffix(".tar.gz")
        home = root / name / versions[name]
        home.parent.mkdir(parents=True)
        demo_bundles.unpack(bundle.read_bytes(), home)
    staged = StagedDemos(_COMMIT, versions)
    staged.write(root)
    return staged


def _run(
    python: str,
    command: str,
    work: Path,
    demos: tuple[str, ...],
    *extra: str,
    templates: Path | None = None,
) -> None:
    """``provisa.api.demo_template_prepare <command>``, as the image's build runs it there."""
    env = {**os.environ, "PROVISA_CONFIG": str(_REPO / "config" / "provisa-install-base.yaml")}
    if templates is not None:
        env[TEMPLATES_ENV] = str(templates)
    done = subprocess.run(
        [
            python,
            "-m",
            "provisa.api.demo_template_prepare",
            command,
            str(work),
            "--demos",
            ",".join(demos),
            "--init-sql",
            str(_REPO / "db" / "init.sql"),
            "--timeout",
            "600",
            *extra,
        ],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=1500,
        check=False,
    )
    print(done.stdout[-6000:])
    print(done.stderr, file=sys.stderr)
    if done.returncode != 0:
        # The run prints its tier's log's tail alone: a demo refused before the last one is not in it.
        for log in sorted(work.glob("*.log")):
            said = log.read_text(errors="replace").splitlines()
            raised = dict.fromkeys(line for line in said if _RAISED.match(line))
            print(f"{log.name} raised:", *raised, sep="\n  ")
    assert done.returncode == 0, f"{command}: {done.stderr[-6000:]}"


def _print_view_records(templates: Path, demos: tuple[str, ...]) -> None:
    """What each export holds of its views: every definition, and every build recorded."""
    for name in demos:
        held = json.loads((templates / name / "template.json").read_text())["tables"]
        for table, wanted in (("materialized_views", "id"), ("mv_build_state", "status")):
            for path in sorted((templates / name / "data").glob(f"*/{table}.copy")):
                columns = held[f"{path.parent.name}.{table}"]["columns"]
                key = columns.index("id" if table == "materialized_views" else "mv_id")
                rows = [line.split("\t") for line in path.read_text().splitlines()]
                said = sorted(f"{row[key]}={row[columns.index(wanted)]}" for row in rows)
                print(f"{name} {path.parent.name}.{table}:", *said, sep="\n  ")


@pytest.mark.parametrize("opened", _OPENED.values(), ids=_OPENED)
def test_a_visitor_reads_a_live_store_demo_whose_stores_moved_since_its_template_was_built(
    tmp_path, monkeypatch, opened
):
    demos = tuple(dict.fromkeys(opened))
    stager = _stager()
    # Stores of this test's own, taken down with their data at its end.
    monkeypatch.setattr(stager, "PREPARE_PROJECT", f"provisa-demo-moved-{os.getpid()}")
    build, node, templates = tmp_path / "build", tmp_path / "node", tmp_path / "templates"
    bundles = build / "data" / "demo-bundles"
    python = _image_python(tmp_path / "python")
    staged = _stage(bundles, tmp_path / "built", demos)
    try:
        stager.start_stores(bundles)
        (build / "home").mkdir()
        _run(python, "prepare", build, demos, "--out", str(templates))
        _print_view_records(templates, demos)
        before = stager.store_ports(bundles, staged)

        stager.move_stores(bundles, staged)
        after = stager.store_ports(bundles, staged)
        assert before.keys() == after.keys() and not set(before.values()) & set(after.values())

        shutil.copytree(bundles, node / "data" / "demo-bundles")
        # Opens a sandbox of each, and reads its stores as its visitor does.
        _run(python, "open", node, opened, templates=templates)
        said = (node / "open.log").read_text().splitlines()
        refused = [line for line in said if "table not queryable" in line and "'shipping'" in line]
        assert refused == [], "the engine could not attach storefront's shipping service"
    finally:
        for project in stager.store_projects(staged):
            subprocess.run(["docker", "compose", "-p", project, "down", "-v"], check=False)
