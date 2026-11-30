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

from tests.integration.regions_tier import regions_tier, serves_on_regions_tier
from tests.integration.test_demo_sandboxes_e2e import _JWT_SECRET, _deployment_config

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


def published_demos() -> list[str]:
    return sorted(
        spec.parent.name
        for spec in _NAMED.glob("*/demo.yaml")
        if yaml.safe_load(spec.read_text()).get("published") is True
    )


def _bundle(demo: str, out: Path) -> Path:
    """The demo's bundle: the one built for this run when there is one, else built now."""
    built = os.environ.get(_BUILT)
    if built:
        found = sorted(Path(built).glob(f"{demo}-*.tar.gz"))
        if found:
            assert len(found) == 1, f"{built} holds {len(found)} bundles of {demo}: {found}"
            return found[0]
    done = subprocess.run(
        [sys.executable, str(_SCRIPT), "build", demo, "--out", str(out), "--timeout", "1500"],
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
            assert (bundles / demo / "ready").read_text().strip() == version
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


@contextlib.contextmanager
def _plain_tier(
    demo: str, bundle: Path, work: Path, *, control_plane: str = "postgres"
) -> Iterator[tuple[Any, Path]]:
    """``control_plane``: IsolatedServer's; "own" for a tier restarted on its own record of what
    it built (a template another test recorded in the shared one has no folder here)."""
    from tests.integration.demo_registry import DemoRegistry
    from tests.integration.isolated_server import IsolatedServer

    registry = DemoRegistry()
    registry.start()
    server = None
    try:
        print(registry.push(bundle))
        bundles = work / "data" / "demo-bundles"
        synced = registry.sync(demo, bundles)
        print(synced.stdout, synced.stderr)
        assert synced.returncode == 0, (demo, synced.stdout, synced.stderr)
        config = work / "config.yaml"
        _deployment_config(config)
        # The deployment's naming is the one every org's schema is named by: the cloud's sandbox
        # tier runs on config/provisa-install-base.yaml (first-launch.sh), whose domain prefix the
        # demos' example queries and Cypher labels are written against (c__viewChurnFeatures).
        served = yaml.safe_load(config.read_text())
        served["naming"] = yaml.safe_load(_CLOUD_TIER_CONFIG.read_text())["naming"]
        config.write_text(yaml.safe_dump(served))
        server = IsolatedServer(
            f"visitor{demo}",
            engine="duckdb",
            config=str(config),
            control_plane=control_plane,
            auth=_AUTH,
            env={
                "PROVISA_SANDBOX_TIER": "true",
                "PROVISA_DEMO_BUNDLES": demo,
                "PROVISA_DEMO_REGISTRY": registry.url,
                "PROVISA_DATA_DIR": str(work / "data"),
                "PROVISA_LOGS_ALLOWED_ROOTS": str(bundles),
            },
        )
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
    """The visitor's "Role: All", as the page's role picker sends it (AuthContext.tsx): every role
    the visitor is assigned, those reaching only the control plane last, the rest by id."""
    me = httpx.get(f"{tier.base_url}/auth/me", headers=token, timeout=60)
    assert me.status_code == 200, me.text
    assigned = {a["role_id"] for a in me.json()["assignments"]}
    listed = httpx.post(
        f"{tier.base_url}/admin/graphql",
        json={"query": "{ roles { id capabilities } }"},
        headers=token,
        timeout=60,
    )
    assert listed.status_code == 200 and not listed.json().get("errors"), listed.text
    roles = [r for r in listed.json()["data"]["roles"] if r["id"] in assigned]
    assert roles, (assigned, listed.text)
    roles.sort(key=lambda r: ("cross_org" in r["capabilities"], r["id"]))
    return ",".join(r["id"] for r in roles)


def _answered(what: str, resp: httpx.Response, sql: str | None = None) -> tuple[str, Any]:
    """A step's request, answered as its page shows it: with rows, or a spec or schema -- or, for a
    step reading a materialized view outside its read window, the refusal naming that view, which
    is what the page shows then (REQ-2066; the provisioning tour's close step)."""
    if resp.status_code == 503 and sql is not None:
        refused = resp.json()
        view = refused.get("params", {}).get("view")
        if refused.get("code") == "data.view_outside_load_window" and view and view in sql:
            return f"{what}: refused outside {view}'s read window", None
    assert resp.status_code == 200, (what, resp.status_code, resp.text[:2000])
    body = resp.json()
    if isinstance(body, dict) and "data" in body:
        assert not body.get("errors"), (what, resp.text[:2000])
        data = body["data"]
        if isinstance(data, list):  # a JSON:API document: its resources
            assert data, (what, resp.text[:2000])
            return f"{what}: {len(data)} rows", data
        assert data and all(data.values()), (what, resp.text[:2000])
        counts = [len(v) if isinstance(v, list) else 1 for v in data.values()]
        return f"{what}: {sum(counts)} rows", data
    assert body, (what, resp.text[:2000])
    return f"{what}: {len(body) if isinstance(body, list) else 'answered'}", body


#: How many first queries reach a new sandbox at once: a visitor's tabs, and its tour's warm-up.
_AT_ONCE = 4
#: The longest a first query may take: the cloud's request timeout (config/provisa-install.yaml,
#: limits.request_timeout).
_FIRST_QUERY_S = 60.0


def _first_queries_at_once(tier, token: dict[str, str]) -> str | None:
    """The demo's first example query, sent ``_AT_ONCE`` times at once into the newly opened
    sandbox as "Role: All": each is the sandbox's first read of what the query reads, whose store
    each would attach. One store attached by two reads at once was refused as unreachable (503
    query.home_region_unavailable, R509-AQ, retail's EU view). Each answers alike within the
    request timeout; a read of a materialized view outside its read window is refused naming it,
    as the page shows then. None when the demo has no example query to send."""
    from concurrent.futures import ThreadPoolExecutor

    from provisa.api.demo_warmup import _is_subscription
    from provisa.core.demo import example_queries

    queries = [q for q in example_queries(tier.directory) if not _is_subscription(q["query"])]
    if not queries:
        return None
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
    return f"{first['name']} x{_AT_ONCE} at once: {said[0]}"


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


def _view_status(tier, token: dict[str, str], view: str) -> str | None:
    listed = httpx.post(
        f"{tier.base_url}/admin/graphql",
        json={"query": "{ mvList { id status } }"},
        headers={**token, "X-Provisa-Role": _all_roles(tier, token)},
        timeout=60,
    )
    assert listed.status_code == 200 and not listed.json().get("errors"), listed.text
    table = view.split(".")[-1].strip('"')
    return next(
        (m["status"] for m in listed.json()["data"]["mvList"] if m["id"] == f"view-{table}"), None
    )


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


class Walk:
    """The visitor's page state through the tour, as demoTour.ts keeps it: the page the tour is on,
    the role the app acts as (the header's picker), the SQL explorer's run-as role, the value an
    ``as_recorded_from`` step binds to the next statement's $1 (REQ-2083), and the environment
    every request after an ``env`` step is served from."""

    def __init__(self, tier, token: dict[str, str]) -> None:
        self.tier = tier
        self.token = token
        self.app_role = _all_roles(tier, token)
        self.all_roles = self.app_role
        self.sql_role: str | None = None
        self.page: str | None = None
        self.env: str | None = None
        self.bound: list[str] = []
        self.answers: dict[str, list[dict]] = {}

    def _role(self, chosen: str) -> str:
        return self.all_roles if chosen == "all" else chosen

    def choose(self, step: dict) -> None:
        self.page = step.get("route", self.page)
        if "role" in step:
            if "," in step["role"] or self.page == "/sql":
                self.sql_role = self._role(step["role"])
            else:
                self.app_role = self._role(step["role"])
        if "env" in step:
            self.env = step["env"]
        if "as_recorded_from" in step:
            taken = step["as_recorded_from"]
            self.bound = [str(self.answers[taken["step"]][taken["row"]][taken["column"]])]

    def headers(self, *, sql: bool) -> dict[str, str]:
        sent = {
            **self.token,
            "X-Provisa-Role": (self.sql_role or self.app_role) if sql else self.app_role,
        }
        if self.env is not None:
            sent["x-provisa-env"] = self.env
        return sent

    def send(
        self, what: str, method: str, path: str, body: dict | None, *, sql: str | None = None
    ) -> Any:
        # A step reading what the sandbox lands after it opens (a demo's log files, first read on
        # their first query) waits for it, as the visitor's page does.
        deadline = time.monotonic() + 300
        while True:
            resp = httpx.request(
                method,
                f"{self.tier.base_url}{path}",
                json=body,
                headers=self.headers(sql=sql is not None),
                timeout=300,
            )
            try:
                said, answer = _answered(what, resp, sql)
                self.walked.append(said)
                return answer
            except AssertionError as unanswered:
                if time.monotonic() > deadline:
                    raise _failed(self.tier, str(unanswered)) from unanswered
                time.sleep(5)

    def run(self, directory: Path) -> list[str]:
        from provisa.api.demo_warmup import _EXPLORERS, _is_subscription
        from provisa.core.demo import demo_tour, example_queries

        examples = {q["name"]: q["query"] for q in example_queries(directory)}
        self.walked: list[str] = []
        for step in demo_tour(directory):
            self.choose(step)
            key = step["key"]
            if "sql" in step:
                # A bound value goes with this statement alone, as the page sends it.
                body = {"sql": step["sql"], **({"params": self.bound} if self.bound else {})}
                self.bound = []
                answer = self.send(f"{key} (sql)", "POST", "/data/sql", body, sql=step["sql"])
                if answer is not None:  # None: refused outside a view's read window (_answered)
                    self.answers[key] = answer["sql"]
            if step.get("mcp_connect"):
                # The explorer's Connect panel reads the MCP server's status; the agent's own
                # questions (mcp) are answered live by a model, so the walk sends none.
                self.send(f"{key} (mcp-connect)", "GET", "/admin/mcp-server", None)
            if "region" in step or step.get("purposes"):
                # The regions the page lists, as the visitor reads them: the Platform page's, read-only
                # in a sandbox (REQ-1922), or the org's, which Admin > Regions and Federation's tab
                # per region both read.
                path = (
                    "/admin/platform/regions"
                    if self.page == "/admin/platform"
                    else "/admin/regions"
                )
                self.send(f"{key} (regions)", "GET", path, None)
            if "cypher" in step:
                self.send(f"{key} (cypher)", "POST", "/data/cypher", {"query": step["cypher"]})
            if "example" in step and not _is_subscription(examples[step["example"]]):
                query = {"query": examples[step["example"]]}
                self.send(f"{key} (graphql)", "POST", "/data/graphql", query)
            for kind in ("api", "jsonapi"):
                if kind in step:
                    method, _, path = (
                        step[kind].partition(" ") if kind == "api" else ("GET", "", step[kind])
                    )
                    self.send(f"{key} ({kind})", method, path, None)
        for method, path, body in _EXPLORERS:
            self.send(path, method, path, body)
        return self.walked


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
    from provisa.api.demo_sandbox import CLOSE_GRACE_S

    free = _places_free(tier)
    sandbox = _open_sandbox(tier)
    assert _places_free(tier) == free - 1
    token = {"Authorization": f"Bearer {sandbox['token']}", "x-org-provisa": sandbox["org_id"]}
    print(_first_queries_at_once(tier, token))
    print("\n".join(_views_follow_their_stream(tier, token)))

    walked = Walk(tier, token).run(tier.directory)
    print("\n".join(walked))
    from provisa.core.demo import demo_tour

    steps = {s["key"] for s in demo_tour(tier.directory)}
    spec = yaml.safe_load((tier.directory / "demo.yaml").read_text())
    if spec.get("tour") == "core":
        # Toured by the product's core tour (no tour.yaml of its own): the explorers are walked,
        # and the tour's source form's values saved from the org's own copy where the demo ships it.
        assert not steps, f"{tier.demo} is toured by the core tour and has a tour of its own"
        built = _build_live_source(tier, token)
        print("\n".join(built))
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
