# Copyright (c) 2026 Kenneth Stott
# Canary: 2cf56750-7be5-4bf3-af13-69ae6bc33298
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a visitor's path through each published demo, served from its bundle (REQ-2006, REQ-2049,
REQ-2065).

The ``test`` instance. For each demo whose demo.yaml says ``published: true``: its bundle, built as
demo-bundles.yml builds it, is published to a registry of this test's own; the node's sync pulls it
and brings up its run-time stores; a sandbox tier serving only that demo starts. Then, as the demos
page and the tour do it:

- the visitor opens a sandbox through the public route (``POST /public/demos/<name>``), taking a
  place;
- every view the demo keeps is built, or is within three minutes of the open;
- each tour step that runs something runs as the visitor, with the visitor's token, through the
  transport its page uses, in the role, environment and time travel the steps before it chose (as
  provisa-ui/src/tour/demoTour.ts sets them), and answers with rows (or, reading a materialized
  view outside its read window, with the refusal naming it, as the page shows then);
- the demo's first example query, sent several times at once as the sandbox opens (a visitor's
  tabs and its tour's warm-up), answers each the same, within the cloud's request timeout;
- the tab closes it (``POST /sandboxes/closing``): once the grace has passed it is deleted, its place
  is free again, and its token reaches nothing.

A demo that cannot be opened, or a step whose query fails or answers nothing, fails its parameter,
by name, before the bundle is published (demo-bundles.yml runs this test on the bundle it built).
"""

# Requirements: REQ-2006, REQ-2049, REQ-2065, REQ-2033

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from scripts.demo_walk import Walk, all_roles, published_demos
from tests.integration.regions_tier import regions_tier, serves_on_regions_tier
from tests.integration.test_demo_sandboxes_e2e import _JWT_SECRET, _deployment_config
from tests.pg_control_plane import ControlPlane

# local_platform: the tier's control plane is the local platform's, no shared stack (only the
# demo's own stores run in Docker). demo_walk: each demo's bundle is built and walked on its own, in
# demo-bundles.yml and scripts/test-all's opt-in lane, never in a default lane.
pytestmark = [pytest.mark.integration, pytest.mark.local_platform, pytest.mark.demo_walk]

_REPO = Path(__file__).resolve().parents[2]
_NAMED = _REPO / "demo" / "named"
_SCRIPT = _REPO / "scripts" / "demo_bundle.py"
_CLOUD_TIER_CONFIG = _REPO / "config" / "provisa-install-base.yaml"
#: A directory of bundles already built from this checkout (demo-bundles.yml sets it to the one it
#: just built, so the bundle it publishes is the one walked here). A demo with no bundle there is
#: built by this test, as that workflow builds it.
_BUILT = "PROVISA_TEST_DEMO_BUNDLES_DIR"


def _bundle(demo: str, out: Path, named: Path = _NAMED) -> Path:
    """The demo's bundle: the one built for this run when there is one, else built now from its
    directory under ``named``."""
    built = os.environ.get(_BUILT)
    if built:
        found = sorted(Path(built).glob(f"{demo}-*.tar.gz"))
        if found:
            assert len(found) == 1, f"{built} holds {len(found)} bundles of {demo}: {found}"
            return found[0]
    done = subprocess.run(
        [sys.executable, str(_SCRIPT), "build", demo, "--out", str(out), "--timeout", "1500"]
        + ["--named-dir", str(named)],
        capture_output=True,
        text=True,
        timeout=3600,
    )
    print(done.stdout[-4000:])
    # Whole: an assertion's message is cut to a line, and a failing step says why on stderr.
    print(done.stderr, file=sys.stderr)
    assert done.returncode == 0, (demo, done.stdout[-4000:], done.stderr[-8000:])
    (bundle,) = out.glob(f"{demo}-*.tar.gz")
    return bundle


@pytest.fixture(params=published_demos())
def tier(request, tmp_path_factory):
    """A sandbox tier serving the demo ``request.param`` from its bundle, as the cloud's node does:
    the bundle in a registry of this test's own, pulled by the node's sync, its stores up. A demo
    whose demo.yaml names regions is served by a regions tier node, as the cloud's regions tier
    serves it; every other demo by the plain sandbox tier."""
    demo = request.param
    work = tmp_path_factory.mktemp(f"visitor_{demo}")
    bundle = _bundle(demo, work / "built")
    version = bundle.name.removeprefix(f"{demo}-").removesuffix(".tar.gz")
    project = f"provisa-demo-{demo}-{version}"
    serve = _regions_tier if serves_on_regions_tier(_NAMED / demo) else _plain_tier
    try:
        with serve(demo, bundle, work) as (server, bundles):
            # The node's record of what it copied out of the image (demo_stores.place): the
            # stores unit leaves no per-demo "ready" marker (REQ-2006, amended 2026-12-05).
            recorded = json.loads((bundles / "demo-image.json").read_text())["demos"][demo]
            assert recorded == version
            server.demo = demo
            server.directory = bundles / demo / version
            yield server
    finally:
        subprocess.run(["docker", "compose", "-p", project, "down", "-v"], check=False)


_AUTH = {"provider": "basic", "jwt_secret": _JWT_SECRET, "assignments_source": "provisa"}


@contextlib.contextmanager
def _regions_tier(demo: str, bundle: Path, work: Path) -> Iterator[tuple[Any, Path]]:
    bundles = work / "data" / "demo-bundles"
    env = {"PROVISA_LOGS_ALLOWED_ROOTS": str(bundles)}
    with regions_tier(f"visitor{demo}", demo, bundle, work, auth=_AUTH, env=env) as served:
        server, _stack, synced_into = served
        yield server, synced_into


def _cloud_tier_config(path: Path) -> None:
    """The plain tier's config.yaml at ``path``, its orgs named as the cloud's sandbox tier names
    them (config/provisa-install-base.yaml, first-launch.sh): its naming block, whose domain prefix
    the demos' example queries and Cypher labels are written against (c__viewChurnFeatures), with
    the domains that block stands beside -- it turns domains off, and a config that names any then
    is refused at the start (REQ-2400)."""
    _deployment_config(path)
    served = yaml.safe_load(path.read_text())
    cloud = yaml.safe_load(_CLOUD_TIER_CONFIG.read_text())
    served["naming"], served["domains"] = cloud["naming"], cloud["domains"]
    path.write_text(yaml.safe_dump(served))


def _plain_server(
    demo: str, config: Path, work: Path, bundles: Path, control_plane: str | ControlPlane
) -> Any:
    """The plain tier's server, not yet started: its data directory under ``work``."""
    from tests.integration.isolated_server import IsolatedServer

    return IsolatedServer(
        f"visitor{demo}",
        engine="duckdb",
        config=str(config),
        control_plane=control_plane,
        auth=_AUTH,
        env={
            "PROVISA_SANDBOX_TIER": "true",
            "PROVISA_DEMO_BUNDLES": demo,
            "PROVISA_DATA_DIR": str(work / "data"),
            "PROVISA_LOGS_ALLOWED_ROOTS": str(bundles),
        },
    )


@contextlib.contextmanager
def _plain_tier(
    demo: str, bundle: Path, work: Path, *, control_plane: str | ControlPlane = "own"
) -> Iterator[tuple[Any, Path]]:
    """``control_plane``: IsolatedServer's; "own" by default: the tier has a data directory, and so
    a master key, of its own, and on the session's shared plane it refuses to start once another
    deployment has stored a secret there under another key (REQ-918). A ControlPlane for a tier
    started outside a test session (demo_tour_tier.py)."""
    from tests.integration.demo_registry import DemoRegistry

    registry = DemoRegistry()
    registry.start()
    server = None
    try:
        print(registry.push(bundle))
        bundles = work / "data" / "demo-bundles"
        synced = registry.start_stores(demo, bundles)
        print(synced.stdout, synced.stderr)
        assert synced.returncode == 0, (demo, synced.stdout, synced.stderr)
        config = work / "config.yaml"
        _cloud_tier_config(config)
        server = _plain_server(demo, config, work, bundles, control_plane)
        server.start(timeout=600)
        yield server, bundles
    finally:
        if server is not None:
            server.stop_process()
        registry.stop()


def _open_sandbox(tier) -> dict:
    """What the demos page sends when a visitor opens the demo: a sandbox of the visitor's own,
    once its template is ready."""
    deadline = time.monotonic() + 1800
    while True:
        opened = httpx.post(f"{tier.base_url}/public/demos/{tier.demo}", timeout=600)
        if opened.status_code == 200:
            tier.open_s = opened.elapsed.total_seconds()
            return opened.json()
        if not (
            opened.status_code == 503 and opened.json().get("code") == "sandbox.demo_not_ready"
        ):
            raise _failed(tier, f"opening it answered {opened.status_code}: {opened.text}")
        if _status(tier)["state"] == "failed":
            raise _failed(tier, "its template could not be prepared")
        if time.monotonic() > deadline:
            raise _failed(tier, "its template was never ready")
        time.sleep(5)


def _failed(tier, why: str) -> AssertionError:
    """A failure of ``tier``'s demo, its server's whole log kept beside the run's results (the
    workflow uploads PROVISA_TEST_LOG_DIR) and its end in the message, unshortened."""
    text = tier.dump_stderr_debug()
    log = Path(os.environ.get("PROVISA_TEST_LOG_DIR", tier.directory.parent)) / (
        f"visitor-walk-{tier.demo}-server.log"
    )
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(text)
    return AssertionError(f"{tier.demo}: {why}\nserver log {log}; its end:\n{text[-6000:]}")


def _status(tier) -> dict:
    status = httpx.get(f"{tier.base_url}/public/demos/{tier.demo}/status", timeout=60)
    assert status.status_code == 200, status.text
    return status.json()


def _places_free(tier) -> int:
    return _status(tier)["places_free"]


def _all_roles(tier, token: dict[str, str]) -> str:
    with httpx.Client(base_url=tier.base_url) as client:
        return all_roles(client, token)


#: How many first queries reach a new sandbox at once: a visitor's tabs, and its tour's warm-up.
_AT_ONCE = 4
#: The longest a first query may take: the cloud's request timeout (config/provisa-install.yaml,
#: limits.request_timeout).
_FIRST_QUERY_S = 60.0


def _first_queries_at_once(tier, token: dict[str, str]) -> list[str]:
    """The demo's first example query, sent ``_AT_ONCE`` times at once into the newly opened
    sandbox as "Role: All": each is the sandbox's first read of what the query reads, whose store
    each would attach. One store attached by two reads at once was refused as unreachable (503
    query.home_region_unavailable, R509-AQ, retail's EU view). Each answers alike within the
    request timeout; a read of a materialized view outside its read window is refused naming it,
    as the page shows then. Nothing said when the demo has no example query to send."""
    from concurrent.futures import ThreadPoolExecutor

    from provisa.api.demo_warmup import _is_subscription
    from provisa.core.demo import example_queries

    queries = [q for q in example_queries(tier.directory) if not _is_subscription(q["query"])]
    if not queries:
        return []
    first = min(queries, key=lambda q: q["name"])
    headers = {**token, "X-Provisa-Role": _all_roles(tier, token)}

    def ask(_: int) -> tuple[httpx.Response, float]:
        started = time.monotonic()
        resp = httpx.post(
            f"{tier.base_url}/data/graphql",
            json={"query": first["query"]},
            headers=headers,
            timeout=300,
        )
        return resp, time.monotonic() - started

    with ThreadPoolExecutor(max_workers=_AT_ONCE) as pool:
        answers = list(pool.map(ask, range(_AT_ONCE)))
    said = []
    for resp, took in answers:
        if resp.status_code == 503 and resp.json().get("code") == "data.view_outside_load_window":
            said.append(f"refused outside {resp.json()['params']['view']}'s read window")
        elif resp.status_code == 200 and not resp.json().get("errors"):
            data = resp.json()["data"]
            said.append(f"{sum(len(v) if isinstance(v, list) else 1 for v in data.values())} rows")
        else:
            raise _failed(tier, f"{first['name']} at once: {resp.status_code} {resp.text[:1500]}")
        if took > _FIRST_QUERY_S:
            raise _failed(tier, f"{first['name']} at once took {took:.1f}s: {said[-1]}")
    if len(set(said)) != 1:
        raise _failed(tier, f"{first['name']} sent at once answered unalike: {said}")
    return [f"{first['name']} x{_AT_ONCE} at once: {said[0]}"]


#: Each demo's views over a live-landed table, with the table they follow: (view, its newest
#: time, the table, its newest time). REQ-2033: the streaming demo's view is refreshed by every
#: batch of orders that lands.
_FOLLOWS_STREAM = {
    "streaming": (
        '"shop"."view_orders_last_five_minutes"',
        "last_order_at",
        '"shop"."orders"',
        "ordered_at",
    ),
}
#: How far a view's newest row may trail its stream's: a batch lands at most every two seconds
#: (push_debounce_max_delay) and the event loop ticks every five; the rest is the request's.
_STREAM_LAG_S = 30.0
#: How long a newly opened sandbox's view may take to be built from its own landing.
_FIRST_BUILD_S = 180.0


def _newest(tier, token: dict[str, str], table: str, column: str) -> datetime:
    resp = httpx.post(
        f"{tier.base_url}/data/sql",
        json={"sql": f"SELECT MAX({column}) AS newest FROM {table}"},
        headers={**token, "X-Provisa-Role": _all_roles(tier, token)},
        timeout=300,
    )
    if resp.status_code != 200:
        raise _failed(tier, f"{table}: {resp.status_code} {resp.text[:1500]}")
    [row] = resp.json()["data"]["sql"]
    if row["newest"] is None:
        raise _failed(tier, f"{table} holds no {column}")
    return datetime.fromisoformat(str(row["newest"]).replace("Z", "+00:00")).replace(tzinfo=None)


def _view_statuses(tier, token: dict[str, str]) -> dict[str, str]:
    """Each view the demo keeps, by id, with its status as the visitor's Views page lists it."""
    listed = httpx.post(
        f"{tier.base_url}/admin/graphql",
        json={"query": "{ mvList { id status lastError } }"},
        headers={**token, "X-Provisa-Role": _all_roles(tier, token)},
        timeout=60,
    )
    assert listed.status_code == 200 and not listed.json().get("errors"), listed.text
    return {
        m["id"]: m["status"] if m["status"] == "fresh" else f"{m['status']}: {m['lastError']}"
        for m in listed.json()["data"]["mvList"]
    }


def _view_status(tier, token: dict[str, str], view: str) -> str | None:
    table = view.split(".")[-1].strip('"')
    return _view_statuses(tier, token).get(f"view-views.{table}")


def _views_ready(tier, token: dict[str, str]) -> list[str]:
    """Every view the demo keeps, ready in the sandbox: as the template built it, or built again
    by the sandbox within ``_FIRST_BUILD_S``. One that never is fails by name."""
    opened = time.monotonic()
    at_open = statuses = _view_statuses(tier, token)
    while unready := {view: s for view, s in statuses.items() if s != "fresh"}:
        if time.monotonic() - opened > _FIRST_BUILD_S:
            raise _failed(tier, f"views never ready: {unready}")
        time.sleep(5)
        statuses = _view_statuses(tier, token)
    return [
        f"views ready: {len(statuses)} of {len(statuses)} after {time.monotonic() - opened:.1f}s",
        *(f"{view} at the open: {status}" for view, status in sorted(at_open.items())),
    ]


@contextlib.contextmanager
def _report(demo: str) -> Iterator[list[str]]:
    """What the walk of ``demo`` found, line by line, kept beside the run's results whether it
    passed or not (PROVISA_TEST_LOG_DIR; demo-bundles.yml shows it in the run's summary)."""
    said: list[str] = []
    try:
        yield said
    finally:
        print("\n".join(said))
        if kept := os.environ.get("PROVISA_TEST_LOG_DIR"):
            Path(kept).mkdir(parents=True, exist_ok=True)
            (Path(kept) / f"visitor-walk-{demo}.txt").write_text("\n".join(said) + "\n")


def _views_follow_their_stream(tier, token: dict[str, str]) -> list[str]:
    """A view over a live-landed table answers from the sandbox's own landing, from its first read:
    its newest row trails the stream's by no more than a batch and a tick -- never the rows the
    template held when its listener stopped (cloud, 2026-11-30: opened at 11:05, the streaming
    view answered last_order_at 06:23). The sandbox's event loop then builds it from that landing,
    and it keeps following the stream."""
    followed = _FOLLOWS_STREAM.get(tier.demo)
    if followed is None:
        return []
    view, view_column, table, table_column = followed
    said = []

    def lag() -> float:
        stream = _newest(tier, token, table, table_column)
        answered = _newest(tier, token, view, view_column)
        return (stream - answered).total_seconds()

    first = lag()
    if first > _STREAM_LAG_S:
        raise _failed(tier, f"{view} trails {table} by {first:.0f}s at the sandbox's first read")
    said.append(f"{view} at its first read trails {table} by {first:.1f}s")
    deadline = time.monotonic() + _FIRST_BUILD_S
    while (status := _view_status(tier, token, view)) != "fresh":
        if time.monotonic() > deadline:
            raise _failed(tier, f"{view} was never built from the sandbox's landing: {status}")
        time.sleep(5)
    before = _newest(tier, token, view, view_column)
    time.sleep(15)
    after = _newest(tier, token, view, view_column)
    if after <= before:
        raise _failed(tier, f"{view} built stopped following {table}: {before} then {after}")
    later = lag()
    if later > _STREAM_LAG_S:
        raise _failed(tier, f"{view} built trails {table} by {later:.0f}s")
    said.append(f"{view} built follows {table}: {before} then {after}, trailing {later:.1f}s")
    return said


_CREATE_SOURCE = "mutation CreateSource($input: SourceInput!) { createSource(input: $input) { success message code } }"


def _build_live_source(tier, token: dict[str, str]) -> list[str]:
    """The source the core tour's form is filled in with (REQ-2115), which the tour cancels: saved
    here as the visitor's own Save would send it from the visitor's
    sandbox: supplies.parquet from the org's own copy its demo ships ({files}/supplies.parquet,
    REQ-2101 amended), its table set up as a draft. The copy Provisa publishes is refused here --
    a sandbox may reach no address its demo does not declare -- which is why the demo ships one.
    Sent as the page sends it, as "Role: All": the sandbox role among them is what may register a
    source."""
    acting = {**token, "X-Provisa-Role": _all_roles(tier, token)}
    status = httpx.get(f"{tier.base_url}/setup/status", headers=token, timeout=60)
    assert status.status_code == 200, status.text
    if "supplies.parquet" not in status.json()["demo_org_files"]:
        return []
    domains = httpx.post(
        f"{tier.base_url}/admin/graphql",
        json={"query": "{ domains { id } }"},
        headers=acting,
        timeout=60,
    )
    assert domains.status_code == 200 and not domains.json().get("errors"), domains.text
    domain = domains.json()["data"]["domains"][0]["id"]

    def create(source_id: str, path: str) -> dict:
        resp = httpx.post(
            f"{tier.base_url}/admin/graphql",
            json={
                "query": _CREATE_SOURCE,
                "variables": {
                    "input": {
                        "id": source_id,
                        "type": "parquet",
                        "path": path,
                        "registerTableFromFile": True,
                        "tableDomainId": domain,
                    }
                },
            },
            headers=acting,
            timeout=300,
        )
        assert resp.status_code == 200 and not resp.json().get("errors"), resp.text
        return resp.json()["data"]["createSource"]

    remote = create("supplies_remote", "https://provisa.dev/demo-data/supplies.parquet")
    assert not remote["success"] and "provisa.dev" in remote["message"], remote
    made = create("supplies", "{files}/supplies.parquet")
    if not made["success"]:
        raise _failed(tier, f"the tour's source form's values were refused: {made}")
    return ["stepBuildSource {files}/supplies.parquet saved; the published address refused"]


def test_a_visitor_opens_the_demo_walks_its_tour_and_closes_it(tier):
    with _report(tier.demo) as said:
        _visit(tier, said)


def _visit(tier, said: list[str]) -> None:
    from provisa.api.demo_sandbox import CLOSE_GRACE_S

    free = _places_free(tier)
    asked = time.monotonic()
    sandbox = _open_sandbox(tier)
    said.append(
        f"opened in {tier.open_s:.1f}s; {time.monotonic() - asked:.1f}s after it was first asked "
        "for, its template prepared in between"
    )
    assert _places_free(tier) == free - 1
    token = {"Authorization": f"Bearer {sandbox['token']}", "x-org-provisa": sandbox["org_id"]}
    # One run names everything of the demo that fails: each check is made whatever another found.
    broken: list[AssertionError] = []
    for check in (_first_queries_at_once, _views_follow_their_stream, _views_ready):
        try:
            said += check(tier, token)
        except AssertionError as failed:
            broken.append(failed)
            said.append(f"FAILED {str(failed).splitlines()[0]}")

    with httpx.Client(base_url=tier.base_url) as client:
        walk = Walk(client, token, all_roles(client, token), lambda why: _failed(tier, why))
        try:
            walk.run(tier.directory)
        except AssertionError as failed:
            broken.append(failed)
    walked = walk.walked
    said += [*walked, *(f"FAILED {why}" for why in walk.failed)]
    if broken:
        raise broken[0] if len(broken) == 1 else ExceptionGroup(f"{tier.demo}'s walk", broken)
    from provisa.core.demo import demo_tour

    steps = {s["key"] for s in demo_tour(tier.directory)}
    spec = yaml.safe_load((tier.directory / "demo.yaml").read_text())
    if spec.get("tour") == "core":
        # Toured by the product's core tour (no tour.yaml of its own): the explorers are walked,
        # and the tour's source form's values saved from the org's own copy where the demo ships it.
        assert not steps, f"{tier.demo} is toured by the core tour and has a tour of its own"
        built = _build_live_source(tier, token)
        said += built
        # The core tour's RBAC step opens the Roles page, whose derived rows are read with the
        # page's right (REQ-1327: access_config or user_management); the visitor holds access_config
        # and never user_management, and was refused, the page saying "fetch derived roles failed".
        derived = httpx.get(
            f"{tier.base_url}/admin/derived-roles",
            headers={**token, "X-Provisa-Role": _all_roles(tier, token)},
            timeout=60,
        )
        assert derived.status_code == 200, derived.text
    else:
        ran = any(line.split(" ", 1)[0] in steps for line in walked)
        assert ran, f"{tier.demo}'s tour runs nothing"

    # What sandboxClosing.ts sends as the visitor's tab unloads.
    closed = httpx.post(f"{tier.base_url}/sandboxes/closing", headers=token, timeout=60)
    assert closed.status_code == 204, closed.text
    # Deleted once the grace has passed with no request to it (the reaper runs each minute).
    deadline = time.monotonic() + CLOSE_GRACE_S + 180
    while _places_free(tier) != free:
        if time.monotonic() > deadline:
            raise _failed(tier, "the closed sandbox was not deleted")
        time.sleep(10)
    gone = httpx.post(
        f"{tier.base_url}/data/sql", json={"sql": "SELECT 1"}, headers=token, timeout=60
    )
    assert 400 <= gone.status_code < 500, gone.text  # refused, not served and not a crash
