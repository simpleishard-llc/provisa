# Copyright (c) 2026 Kenneth Stott
# Canary: d9fde2ae-d09d-4b4c-bda7-00cc867394e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): a deploy verifies that every published demo opens and answers its
tour, not only one. scripts/deploy-cloud.sh's verify_sandbox_demos runs scripts/demo_walk.py's
verify against the site: each published demo opened as a visitor opens it, once its template is
ready, its tour walked through the visitor's surfaces, and closed; a step that errors or answers
"still being built" fails the deploy, naming the demo and the step. Here the site is a fake."""

# Requirements: REQ-2006

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from scripts import demo_walk

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]

_TOUR = """steps:
  - key: intro
    route: /graphql
  - key: count
    route: /sql
    sql: SELECT count(*) AS n FROM orders
  - key: graph
    cypher: MATCH (n) RETURN n LIMIT 1
"""


def _named(tmp_path: Path, *demos: str) -> Path:
    for demo in demos:
        directory = tmp_path / demo
        directory.mkdir()
        (directory / "demo.yaml").write_text("published: true\n")
        (directory / "tour.yaml").write_text(_TOUR)
    return tmp_path


class _Site:
    """The public site, as the deploy's verify meets it: ``opens`` answers each open in turn (the
    last repeats), ``answers`` overrides a path's answer for a demo's sandbox."""

    def __init__(self, opens=None, answers=None) -> None:
        self.opens = list(opens or [])
        self.answers = answers or {}
        self.sent: list[tuple[str, str, str | None]] = []
        self.closed: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        org = request.headers.get("x-org-provisa")
        self.sent.append((request.method, path, org))
        opened = re.fullmatch(r"/public/demos/([^/]+)", path)
        if opened:
            demo = opened.group(1)
            if self.opens:
                answer = self.opens.pop(0) if len(self.opens) > 1 else self.opens[0]
                if answer is not None:
                    return answer
            return httpx.Response(200, json={"token": f"t-{demo}", "org_id": f"sbx{demo}"})
        if path == "/sandboxes/closing":
            self.closed.append(org or "")
            return httpx.Response(204)
        demo = (org or "").removeprefix("sbx")
        if (demo, path) in self.answers:
            return self.answers[(demo, path)]
        if path == "/auth/me":
            return httpx.Response(200, json={"assignments": [{"role_id": "analyst"}]})
        if path == "/admin/graphql":
            return httpx.Response(
                200, json={"data": {"roles": [{"id": "analyst", "capabilities": []}]}}
            )
        if path == "/data/sql":
            return httpx.Response(200, json={"sql": [{"n": 3}]})
        if path == "/data/cypher":
            return httpx.Response(200, json=[{"n": {"id": 1}}])
        if path == "/data/graphql":
            return httpx.Response(200, json={"data": {"__schema": {"queryType": {"name": "Q"}}}})
        if path.endswith("/openapi.json"):
            return httpx.Response(200, json={"openapi": "3.1.0"})
        return httpx.Response(404, json={"detail": path})


class _Clock:
    """A clock each sleep moves on: no test waits."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _verify(site: _Site, named: Path, demos: list[str], **kwargs) -> list[str]:
    clock = _Clock()
    with httpx.Client(base_url="http://site", transport=httpx.MockTransport(site)) as client:
        return demo_walk.verify(client, demos, named, clock=clock, sleep=clock.sleep, **kwargs)


def test_every_demo_green_passes_and_each_is_closed(tmp_path):
    named = _named(tmp_path, "alpha", "beta")
    site = _Site()
    assert _verify(site, named, ["alpha", "beta"]) == []
    # Each demo is opened twice (its open time measured both times) and each sandbox closed.
    assert site.closed == ["sbxalpha", "sbxalpha", "sbxbeta", "sbxbeta"]
    for demo in ("alpha", "beta"):
        walked = {(m, p) for m, p, org in site.sent if org == f"sbx{demo}"}
        assert ("POST", "/data/sql") in walked and ("POST", "/data/cypher") in walked
        assert ("GET", "/data/rest/openapi.json") in walked


def test_a_step_error_fails_the_deploy_naming_the_demo_and_the_step(tmp_path):
    named = _named(tmp_path, "alpha", "beta")
    site = _Site(answers={("beta", "/data/sql"): httpx.Response(400, json={"detail": "no orders"})})
    failures = _verify(site, named, ["alpha", "beta"])
    assert len(failures) == 1, failures
    assert failures[0].startswith("beta: count (sql): answered 400"), failures
    assert "no orders" in failures[0]
    # the failing demo is closed too, and its second open
    assert site.closed == ["sbxalpha", "sbxalpha", "sbxbeta", "sbxbeta"]


def test_still_being_built_fails_at_once_naming_the_demo_and_the_step(tmp_path):
    named = _named(tmp_path, "alpha")
    building = httpx.Response(
        504,
        json={
            "code": demo_walk.REPLICA_BUILDING,
            "detail": "the replica of orders is still being built (running for 61s)",
        },
    )
    site = _Site(answers={("alpha", "/data/cypher"): building})
    failures = _verify(site, named, ["alpha"])
    assert len(failures) == 1 and failures[0].startswith("alpha: graph (cypher): still being built")
    # Never sent again: no read in a demo waits on a replica build.
    assert [p for _m, p, _o in site.sent].count("/data/cypher") == 1
    assert site.closed == ["sbxalpha", "sbxalpha"]  # the walked sandbox and the second open


def test_a_graphql_answer_saying_still_being_built_fails_the_step(tmp_path):
    named = _named(tmp_path, "alpha")
    said = httpx.Response(
        200, json={"data": None, "errors": [{"message": "replica of x is still being built"}]}
    )
    site = _Site(answers={("alpha", "/data/graphql"): said})
    (failure,) = _verify(site, named, ["alpha"])
    assert failure.startswith("alpha: /data/graphql: still being built"), failure


def test_an_open_waits_for_the_template_and_its_retried_failure(tmp_path):
    """REQ-2006: a template not ready is built once asked for; one that failed goes back on the
    queue by itself, refused by name until a worker takes it."""
    named = _named(tmp_path, "alpha")
    site = _Site(
        opens=[
            httpx.Response(503, json={"code": "sandbox.demo_not_ready"}),
            httpx.Response(503, json={"code": "sandbox.demo_failed", "detail": "alpha failed"}),
            None,
        ]
    )
    assert _verify(site, named, ["alpha"]) == []
    # three to the first open's ready, one more for the second open
    assert [p for _m, p, _o in site.sent].count("/public/demos/alpha") == 4


def test_an_open_never_ready_by_the_deadline_fails_naming_the_demo(tmp_path):
    named = _named(tmp_path, "alpha", "beta")
    never = httpx.Response(503, json={"code": "sandbox.demo_not_ready", "detail": "preparing"})
    site = _Site(opens=[never])
    failures = _verify(site, named, ["alpha", "beta"], open_deadline_s=60)
    assert [f.split(":", 2)[:2] for f in failures] == [["alpha", " open"], ["beta", " open"]]
    assert "preparing" in failures[0]
    assert site.closed == []  # nothing was opened


def test_an_open_refused_otherwise_fails_at_once(tmp_path):
    named = _named(tmp_path, "alpha")
    site = _Site(opens=[httpx.Response(503, json={"code": "sandbox.demo_stores_failed"})])
    (failure,) = _verify(site, named, ["alpha"])
    assert failure.startswith("alpha: open: answered 503"), failure
    assert [p for _m, p, _o in site.sent].count("/public/demos/alpha") == 1


def test_main_exits_1_listing_every_failure(monkeypatch, capsys):
    monkeypatch.setattr(demo_walk, "published_demos", lambda named: ["alpha", "beta"])
    seen = {}

    def verify(client, demos, named, **kwargs):
        seen["demos"] = demos
        seen["named"] = named
        seen["base"] = str(client.base_url)
        return ["beta: count (sql): answered 400: no orders"]

    monkeypatch.setattr(demo_walk, "verify", verify)
    assert demo_walk.main(["verify", "--site", "https://site.example/"]) == 1
    assert seen == {
        "demos": ["alpha", "beta"],
        "named": demo_walk.NAMED,
        "base": "https://site.example",
    }
    assert "beta: count (sql): answered 400: no orders" in capsys.readouterr().err


def test_main_exits_0_when_every_demo_answers(monkeypatch):
    monkeypatch.setattr(demo_walk, "published_demos", lambda named: ["alpha"])
    monkeypatch.setattr(demo_walk, "verify", lambda client, demos, named, **kwargs: [])
    assert demo_walk.main(["verify", "--site", "https://site.example"]) == 0


def test_the_deploy_verifies_every_published_demo_through_the_shared_walk():
    script = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    body = script[script.index("verify_sandbox_demos() {") :]
    body = body[: body.index("\n}\n")]
    assert '.venv/bin/python -m scripts.demo_walk verify --site "$SITE"' in body
    assert '${named:+--named "$named"}' in body
    deploy_vm = script[script.index("deploy_sandbox_vm() {") :]
    deploy_vm = deploy_vm[: deploy_vm.index("\n}\n")]
    assert deploy_vm.rstrip().endswith("verify_sandbox_demos")
    assert "verify_sandbox_demo\n" not in script  # the one-demo check is gone


def test_the_published_demos_are_the_site_s():
    """scripts/gen-site-demos.mjs gives a card to each demo.yaml with published: true."""
    names = demo_walk.published_demos()
    assert "starthere" in names and "retail" in names and "banking" not in names


def test_named_walks_that_trees_demos_and_tours_not_the_checkouts(tmp_path, monkeypatch):
    """A release runs its tag's demos (519 release check, 2026-12-20): walked from the checkout,
    realcustomers, published on main after the tag, was asked for and refused by the site."""
    named = _named(tmp_path, "alpha")
    (tmp_path / "hidden").mkdir()
    (tmp_path / "hidden" / "demo.yaml").write_text("published: false\n")
    seen = {}

    def verify(client, demos, walked, **kwargs):
        seen["demos"], seen["named"] = demos, walked
        return []

    monkeypatch.setattr(demo_walk, "verify", verify)
    assert demo_walk.main(["verify", "--site", "https://site.example", "--named", str(named)]) == 0
    assert seen == {"demos": ["alpha"], "named": named}


def test_a_tree_with_no_published_demo_fails_the_walk(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(demo_walk, "verify", lambda *a, **k: [])
    assert (
        demo_walk.main(["verify", "--site", "https://site.example", "--named", str(tmp_path)]) == 1
    )
    assert "no published demo" in capsys.readouterr().err


def test_a_release_walks_its_tags_demos():
    """The release arm (RELEASE_TAG) walks demo/named as the tag holds it, fetched and archived
    into the run's stage; a tag it cannot read stops the deploy rather than walking nothing."""
    script = (_REPO / "scripts" / "deploy-cloud.sh").read_text()
    body = script[script.index("verify_sandbox_demos() {") :]
    body = body[: body.index("\n}\n")]
    assert 'named="$(release_demos)" || exit 1' in body
    demos = script[script.index("release_demos() {") :]
    demos = demos[: demos.index("\n}\n")]
    assert 'git -C "$REPO" archive "$RELEASE_TAG" demo/named' in demos
    assert 'fetch_release_tag "$RELEASE_TAG" || exit 1' in demos
    fetch = script[script.index("fetch_release_tag() {") :]
    assert "refs/tags/$1:refs/tags/$1" in fetch[: fetch.index("\n}\n")]
