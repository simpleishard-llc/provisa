# Copyright (c) 2026 Kenneth Stott
# Canary: db59ba60-c05d-4604-a1f1-851c1783ee89
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: the sandbox tier serves the demo bundle its demo image holds (REQ-2049, REQ-2006).

The ``test`` instance: a registry of this test's own (tests/integration/demo_registry.py), a demo
image's bundles staged from it, the node's start (scripts/demo_stores.py place and up-all) run
here as the node's demo stores unit runs it, and a sandbox tier serving the demo ``alpha``
(PROVISA_DEMO_BUNDLES). A visitor's sandbox reads the demo's own source live, from the version the
image's record names. A newer image (a deploy) is served from the first sandbox opened after the
node has started its stores, with the template rebuilt from it; the version it no longer holds is
deleted. The tier asks the node for nothing (REQ-2006, amended 2026-12-05)."""

# Requirements: REQ-2049, REQ-2006

from __future__ import annotations

import sqlite3
import subprocess
import time

import httpx
import pytest

from tests.integration.test_demo_bundle_build_e2e import build, published_demo
from tests.integration.test_demo_sandboxes_e2e import _JWT_SECRET, _deployment_config

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ORG = "bundletiere2e"


@pytest.fixture(scope="module")
def registry():
    from tests.integration.demo_registry import DemoRegistry

    reg = DemoRegistry()
    reg.start()
    yield reg
    reg.stop()


def _publish(registry, named, out, commit: str, rows: list[str]) -> str:
    """Build alpha with ``rows`` and publish it; the version published."""
    source = named / "alpha" / "animals.sqlite"
    db = sqlite3.connect(source)
    db.execute("DELETE FROM animals")
    db.executemany("INSERT INTO animals VALUES (?, ?)", list(enumerate(rows, start=1)))
    db.commit()
    db.close()
    bundle = build(named, "alpha", out, commit)
    registry.push(bundle)
    return bundle.name.removeprefix("alpha-").removesuffix(".tar.gz")


def _start(work, registry) -> subprocess.CompletedProcess:
    """The node's start, for the demo alpha, into the tier's data directory."""
    return registry.start_stores("alpha", work / "data" / "demo-bundles")


def _started(work, registry) -> str:
    done = _start(work, registry)
    assert done.returncode == 0, (done.stdout, done.stderr)
    return registry.served(work / "data" / "demo-bundles", "alpha")


def _with_a_source_of_its_own(config, work) -> None:
    """The tier's deployment configuration with a source and table of its own, as cloud.provisa.dev's
    has (provisa-install.yaml's dq-checker and pet store): a demo org on the tier is described by its
    own registry, never by this file -- a template's replica build once walked this file's sources
    against the template's catalog names and failed (KeyError: 'dq-checker')."""
    import sqlite3

    import yaml

    db = sqlite3.connect(work / "deployment.sqlite")
    db.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT)")
    db.commit()
    db.close()
    raw = yaml.safe_load(config.read_text())
    raw["sources"] = [
        {"id": "deploy-db", "type": "sqlite", "path": str(work / "deployment.sqlite")},
        {
            # The demo deployment's quality-scan source (provisa-install.yaml), of a type a store
            # registers without an engine catalog.
            "id": "dq-checker",
            "type": "great_expectations",
            "mapping": {
                "database": "provisa",
                "host": "localhost",
                "password": "provisa",
                "port": 5439,
                "user": "org_admin",
            },
        },
    ]
    raw["tables"] = [
        {
            "source_id": "deploy-db",
            "domain_id": "ops",
            "schema": "main",
            "table": "notes",
            "columns": [
                {"name": "id", "data_type": "integer", "visible_to": ["org_admin"]},
                {"name": "body", "data_type": "varchar", "visible_to": ["org_admin"]},
            ],
        }
    ]
    config.write_text(yaml.safe_dump(raw))


def _tier(work, registry):
    from tests.integration.isolated_server import IsolatedServer

    config = work / "config.yaml"
    _deployment_config(config)
    _with_a_source_of_its_own(config, work)
    return IsolatedServer(
        _ORG,
        engine="duckdb",
        config=str(config),
        # Its own control plane: a demo's template org (sbxtpl<demo>) is global, so on the
        # session's shared plane every module serving a demo of the same name shares one template,
        # and one module's record of it was served to the next as theirs (release 510).
        control_plane="own",
        auth={"provider": "basic", "jwt_secret": _JWT_SECRET, "assignments_source": "provisa"},
        env={
            "PROVISA_SANDBOX_TIER": "true",
            "PROVISA_DEMO_BUNDLES": "alpha",
            "PROVISA_DATA_DIR": str(work / "data"),
        },
    )


def _open(tier) -> dict:
    deadline = time.monotonic() + 240
    while True:
        opened = httpx.post(f"{tier.base_url}/public/demos/alpha", timeout=300)
        if opened.status_code == 200:
            return opened.json()
        assert opened.json().get("code") == "sandbox.demo_not_ready", (
            opened.text,
            tier.dump_stderr_debug()[-6000:],
        )
        assert time.monotonic() < deadline, tier.dump_stderr_debug()[-6000:]
        time.sleep(2)


def _names(tier, sandbox: dict) -> list[str]:
    rows = httpx.post(
        f"{tier.base_url}/data/sql",
        json={"sql": "SELECT name FROM animals"},
        headers={"Authorization": f"Bearer {sandbox['token']}", "x-org-provisa": sandbox["org_id"]},
        timeout=120,
    )
    assert rows.status_code == 200, rows.text
    return sorted(r["name"] for r in rows.json()["data"]["sql"])


def test_a_newer_images_version_is_served_once_the_node_has_started_it(tmp_path_factory, registry):
    work = tmp_path_factory.mktemp("bundle_tier")
    named = work / "named"
    published_demo(named, "alpha")
    first = _publish(registry, named, work / "out1", "a" * 40, ["ant", "ape"])
    assert _started(work, registry) == first

    tier = _tier(work, registry)
    tier.start(timeout=240)
    try:
        before = _open(tier)
        assert _names(tier, before) == ["ant", "ape"]

        published_demo(work / "named2", "alpha")
        second = _publish(registry, work / "named2", work / "out2", "b" * 40, ["asp", "auk", "ant"])
        assert second != first

        meanwhile = _open(tier)  # published, not in the image the node runs: not served
        assert _names(tier, meanwhile) == ["ant", "ape"]
        bundles = work / "data" / "demo-bundles"
        # The tier asks the node for nothing and writes nothing beside the bundles.
        assert sorted(p.name for p in bundles.iterdir()) == ["alpha", "demo-image.json"]
        assert sorted(p.name for p in (bundles / "alpha").iterdir()) == [first]

        assert _started(work, registry) == second  # a deploy of a newer image
        after = _open(tier)
        assert _names(tier, after) == ["ant", "asp", "auk"]
        # The version the image no longer holds is deleted.
        assert sorted(p.name for p in (bundles / "alpha").iterdir()) == [second]
    finally:
        tier.stop_process()


def test_a_bundle_that_needs_a_newer_provisa_is_refused_by_name(tmp_path_factory, registry):
    work = tmp_path_factory.mktemp("bundle_newer")
    named = work / "named"
    published_demo(named, "alpha", requires="99.0.0")
    bundle = build(named, "alpha", work / "out", "c" * 40)
    registry.push(bundle)

    pulled = registry.pull("alpha", work / "demos")
    assert pulled.returncode == 2
    assert "needs Provisa 99.0.0 or newer; this is Provisa" in pulled.stderr
    assert not (work / "demos" / "alpha").exists() or not any((work / "demos" / "alpha").iterdir())
    staged = _start(work, registry)  # the demo image cannot be staged with it either
    assert staged.returncode != 0
    assert "needs Provisa 99.0.0 or newer" in staged.stderr
    assert not (work / "data" / "demo-bundles" / "demo-image.json").exists()


def test_a_sandbox_is_shown_the_example_queries_of_the_bundle_it_was_opened_from(
    tmp_path_factory, registry
):
    """REQ-2006/REQ-2049: the demo's example queries ride on /setup/status (REQ-2009). The sandbox
    tier serves many demos, so it answers with those of the sandbox's own demo, from its bundle."""
    work = tmp_path_factory.mktemp("bundle_examples")
    named = work / "named"
    demo = published_demo(named, "alpha")
    (demo / "queries").mkdir()
    (demo / "queries" / "1-animals.graphql").write_text(
        "# Every animal\nquery { animals { name } }\n"
    )
    _publish(registry, named, work / "out", "d" * 40, ["ant", "ape"])
    _started(work, registry)
    tier = _tier(work, registry)
    tier.start(timeout=240)
    try:
        sandbox = _open(tier)
        status = httpx.get(
            f"{tier.base_url}/setup/status",
            headers={
                "Authorization": f"Bearer {sandbox['token']}",
                "x-org-provisa": sandbox["org_id"],
            },
            timeout=60,
        )
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["named_demo"] == "alpha", body
        assert body["example_queries"] == [
            {"name": "1-animals", "query": "# Every animal\nquery { animals { name } }\n"}
        ]
    finally:
        tier.stop_process()


def test_a_visitor_reads_what_the_demo_shows_its_admin_and_runs_as_its_own_roles(
    tmp_path_factory, registry
):
    """A demo names its own roles (data_steward, a keeper), never the sandbox role. Its visitor
    holds the sandbox role, which inherits what data_steward is granted (REQ-2155), and the demo's
    own roles, so its tour can run as each (weblogs: its analyst; its bundle walk, run
    38596957161)."""
    import yaml

    work = tmp_path_factory.mktemp("bundle_roles")
    named = work / "named"
    demo = published_demo(named, "alpha")
    config = yaml.safe_load((demo / "config.yaml").read_text())
    config["roles"] = [
        {
            "description": "Test role.",
            "id": "keeper",
            "capabilities": ["query_development"],
            "domain_access": ["zoo"],
        }
    ]
    for column in config["tables"][0]["columns"]:
        column["visible_to"] = (
            ["data_steward", "keeper"] if column["name"] == "name" else ["data_steward"]
        )
    (demo / "config.yaml").write_text(yaml.safe_dump(config))
    _publish(registry, named, work / "out", "e" * 40, ["ant", "ape"])
    _started(work, registry)
    tier = _tier(work, registry)
    tier.start(timeout=240)
    try:
        sandbox = _open(tier)
        assert _names(tier, sandbox) == ["ant", "ape"]
        as_keeper = httpx.post(
            f"{tier.base_url}/data/sql",
            json={"sql": "SELECT name FROM animals"},
            headers={
                "Authorization": f"Bearer {sandbox['token']}",
                "x-org-provisa": sandbox["org_id"],
                "X-Provisa-Role": "keeper",
            },
            timeout=120,
        )
        assert as_keeper.status_code == 200, as_keeper.text
        assert sorted(r["name"] for r in as_keeper.json()["data"]["sql"]) == ["ant", "ape"]
        as_admin = httpx.post(
            f"{tier.base_url}/data/sql",
            json={"sql": "SELECT name FROM animals"},
            headers={
                "Authorization": f"Bearer {sandbox['token']}",
                "x-org-provisa": sandbox["org_id"],
                "X-Provisa-Role": "org_admin",
            },
            timeout=120,
        )
        assert as_admin.status_code == 403, as_admin.text  # REQ-1597: never org_admin itself
    finally:
        tier.stop_process()


def test_a_server_started_on_a_bundle_in_an_older_format_refuses_it_by_name(tmp_path):
    """The maintainer's local-dev: started on weblogs 202610141838-c48b72e45, built before tour.yaml
    named a landing, every /setup/status failed (KeyError 'landing') and the UI never loaded. Such
    a bundle is refused when the server starts, by name, saying to pull the latest."""
    import json

    import yaml

    from tests.integration.isolated_server import IsolatedServer
    from tests.integration.test_demo_sandboxes_e2e import _demo

    _demo(tmp_path / "named", "weblogs", published=True)
    old = tmp_path / "named" / "weblogs"
    (old / "bundle.json").write_text(
        json.dumps(
            {
                "demo": "weblogs",
                "version": "202610141838-c48b72e45",
                "commit": "c" * 40,
                "requires_provisa": "0.1.0",
            }
        )
    )
    (old / "tour.yaml").write_text(yaml.safe_dump({"steps": []}))
    server = IsolatedServer(
        "oldformate2e",
        engine="duckdb",
        config=str(old / "config.yaml"),
        control_plane="own",
        env={"PROVISA_NAMED_DEMO_DIR": str(old), "PROVISA_DATA_DIR": str(tmp_path / "data")},
    )
    with pytest.raises(Exception):  # noqa: B017 - the start fails; what it says is checked below
        server.start(timeout=120)
    try:
        log = server.dump_stderr_debug()
        from provisa.core.demo_bundles import DEMO_FORMAT

        assert (
            "demo weblogs 202610141838-c48b72e45 is in demo format 1; this Provisa reads format "
            f"{DEMO_FORMAT}: pull its latest (start-ui-install.sh --demo weblogs)"
        ) in log, log[-4000:]
    finally:
        server.stop_process()
