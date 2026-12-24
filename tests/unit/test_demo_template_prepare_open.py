# Copyright (c) 2026 Kenneth Stott
# Canary: 7c0e4a2b-91d3-4f6e-b8a5-3e2d1c0f9a47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holders.

"""REQ-2006: the demo image's open stage opens every demo within ``sandbox.max_concurrent``.

Docker Image run 47718138498 opened all 31 demos and closed none, so the 11th onward was refused
``sandbox.at_capacity`` (limit 10). Each sandbox is now closed through its visitor's route once it
opens, and each open waits for a place free. The fake tier below refuses an open beyond its limit
and frees a closed sandbox's place only after a later status ask, as the reaper frees it after
the close grace."""

# Requirements: REQ-2006, REQ-2065

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
import yaml

from provisa.api.demo_template_prepare import open_each, read_stores

pytestmark = pytest.mark.unit

LIMIT = 10


class FakeTier:
    """A sandbox tier with ``LIMIT`` places. A closed sandbox holds its place until ``reap_after``
    more status asks have passed, as the reaper deletes it a grace period after its close."""

    def __init__(self, reap_after: int = 3) -> None:
        self.open: dict[str, str] = {}  # org -> token
        self.closing: dict[str, int] = {}  # org -> status asks until reaped
        self.reap_after = reap_after
        self.most_open = 0
        self.opened: list[str] = []
        self.serial = 0

    def _reap_tick(self) -> None:
        for org in list(self.closing):
            self.closing[org] -= 1
            if self.closing[org] <= 0:
                del self.closing[org]
                del self.open[org]

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/status"):
            self._reap_tick()
            return httpx.Response(200, json={"places_free": max(LIMIT - len(self.open), 0)})
        if request.method == "POST" and path == "/sandboxes/closing":
            org = request.headers["x-org-provisa"]
            if self.open.get(org) is None or request.headers["authorization"] != (
                f"Bearer {self.open[org]}"
            ):
                return httpx.Response(403, json={"code": "sandbox.not_its_visitor"})
            self.closing.setdefault(org, self.reap_after)
            return httpx.Response(204)
        if request.method == "POST" and path.startswith("/public/demos/"):
            if len(self.open) >= LIMIT:
                return httpx.Response(
                    503, json={"code": "sandbox.at_capacity", "params": {"limit": LIMIT}}
                )
            self.serial += 1
            org, token = f"sbx{self.serial}", f"tok{self.serial}"
            self.open[org] = token
            self.most_open = max(self.most_open, len(self.open))
            self.opened.append(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"org_id": org, "token": token})
        return httpx.Response(404)


def _client(tier: FakeTier) -> httpx.Client:
    return httpx.Client(base_url="http://tier", transport=httpx.MockTransport(tier.handle))


def test_every_demo_opens_within_the_limit_when_there_are_more_demos_than_places():
    tier = FakeTier()
    demos = [f"demo{i}" for i in range(31)]
    with _client(tier) as client:
        failed = open_each(client, demos, 60, sleep=lambda _s: None)
    assert failed == []
    assert tier.opened == demos
    assert tier.most_open <= LIMIT


def test_an_open_refused_for_want_of_a_place_is_a_failure_not_an_open():
    class NoClose(FakeTier):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/status"):
                return httpx.Response(200, json={"places_free": 1})  # says free, is not
            return super().handle(request)

    tier = NoClose(reap_after=10**9)
    demos = [f"demo{i}" for i in range(LIMIT + 1)]
    with _client(tier) as client:
        failed = open_each(client, demos, 60, sleep=lambda _s: None)
    assert len(failed) == 1
    assert failed[0].startswith(f"demo{LIMIT}: 503")
    assert "sandbox.at_capacity" in failed[0]


def test_no_place_freed_in_the_timeout_fails_the_demo_by_name():
    tier = FakeTier(reap_after=10**9)  # a closed sandbox is never reaped
    clock = iter(range(0, 10**6, 10))
    demos = [f"demo{i}" for i in range(LIMIT + 1)]
    with _client(tier) as client:
        failed = open_each(client, demos, 60, clock=lambda: next(clock), sleep=lambda _s: None)
    assert failed == [f"demo{LIMIT}: no place free in 60s"]
    assert tier.most_open == LIMIT


def test_a_refused_close_fails_the_demo_by_name():
    class RefusesClose(FakeTier):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/sandboxes/closing":
                return httpx.Response(403, json={"code": "sandbox.not_its_visitor"})
            return super().handle(request)

    with _client(RefusesClose()) as client:
        failed = open_each(client, ["weblogs"], 60, sleep=lambda _s: None)
    assert failed == ["weblogs: close answered 403 " + '{"code": "sandbox.not_its_visitor"}']


def test_a_failed_opens_traceback_is_shown_whatever_the_tier_logs_after_it(tmp_path, capsys):
    """Docker Image run 51394797013: opioids answered 500 RuntimeError, and the 200 lines of the
    tier's log the run ended with began seven demos later."""
    log = tmp_path / "open.log"
    log.write_text("ERROR:    of a demo opened before\nTraceback (most recent call last):\n")

    class Refuses(FakeTier):
        def handle(self, request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if request.method != "POST" or not path.startswith("/public/demos/"):
                return super().handle(request)
            name = path.rsplit("/", 1)[1]
            with log.open("a") as out:
                if name == "opioids":
                    out.write(
                        "WARNING:  its schema took 0.8s\n"
                        "ERROR:    demo sandbox sbx1 of opioids could not be opened; removing it\n"
                        "Traceback (most recent call last):\n"
                        '  File "/app/provisa/api/demo_replicas.py", line 1, in it\n'
                        "RuntimeError: what was raised\n"
                    )
                out.writelines(f"INFO:     of {name}, line {i}\n" for i in range(300))
            if name == "opioids":
                return httpx.Response(500, json={"type": "RuntimeError"})
            return super().handle(request)

    with _client(Refuses()) as client:
        failed = open_each(
            client, ["reproduce", "opioids", "pharma"], 60, log=log, sleep=lambda _s: None
        )
    assert len(failed) == 1 and failed[0].startswith("opioids: 500")
    said = capsys.readouterr().out
    assert "RuntimeError: what was raised" in said
    assert "demo_replicas.py" in said
    assert "of a demo opened before" not in said
    assert "its schema took" not in said and "line 1\n" not in said.replace("line 1, in it", "")


# -- the walk of an opened demo's tour (REQ-2006, 2026-12-12) --------------------------------------

_NAMED = Path(__file__).resolve().parents[2] / "demo" / "named"
_VISITOR = {"Authorization": "Bearer tok1", "X-Org-Provisa": "sbx1"}


_ROWS = httpx.Response(200, json={"data": {"sql": [{"n": 1}]}})


def _reads(answer, demo: str = "affirmation") -> tuple[str | None, list[httpx.Request]]:
    """What ``read_stores`` says of ``demo`` whose every read is answered ``answer(request)``, and
    the reads it sent, on a clock its waits alone move."""
    sent: list[httpx.Request] = []
    now = [0.0]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/me":
            return httpx.Response(200, json={"assignments": [{"role_id": "sandbox"}]})
        if request.url.path == "/admin/graphql":
            roles = [{"id": "sandbox", "capabilities": []}]
            return httpx.Response(200, json={"data": {"roles": roles}})
        sent.append(request)
        return answer(request)

    def sleep(seconds: float) -> None:
        now[0] += seconds

    with httpx.Client(base_url="http://tier", transport=httpx.MockTransport(handle)) as client:
        why = read_stores(client, _NAMED / demo, _VISITOR, clock=lambda: now[0], sleep=sleep)
    return why, sent


def test_a_demo_whose_live_source_is_refused_fails_by_name():
    """The refusal cloud.provisa.dev's visitors read; every demo still opened."""
    refusal = "This org's sources may reach only public addresses; '127.0.0.1' is not one"
    why, _sent = _reads(lambda _r: httpx.Response(403, json={"detail": refusal}))
    assert why is not None and "answered 403" in why and refusal in why

    with _client(FakeTier()) as client:
        failed = open_each(
            client, ["affirmation"], 60, read=lambda _n, _v: why, sleep=lambda _s: None
        )
    assert failed == [f"affirmation: {why}"]


def test_a_demo_whose_stores_answer_is_read_as_its_tour_reads_it():
    why, sent = _reads(lambda _r: _ROWS)
    assert why is None
    assert {"/data/sql", "/data/graphql"} <= {r.url.path for r in sent}
    assert all(r.headers["x-org-provisa"] == "sbx1" for r in sent)


@pytest.mark.parametrize("code", ["data.replica_building", "data.view_being_rebuilt"])
def test_a_read_waiting_on_a_build_fails_the_demo_as_the_deploys_walk_fails_it(code):
    """REQ-2006, amended 2026-11-30: every dataset a demo reads is built into its template before
    it is ready, so no read waits on a build. Sent again here, one passed the image's check and
    failed the deploy's walk (521, 2026-12-24)."""
    answers = iter([httpx.Response(503, json={"code": code, "params": {"view": "v"}})])
    why, sent = _reads(lambda _r: next(answers, _ROWS))
    assert why is not None and code in why
    assert len([r for r in sent if r.content == sent[0].content and r.url == sent[0].url]) == 1


def test_a_view_outside_its_window_is_answered_by_its_refusal_at_whatever_hour():
    refusal = {"code": "data.view_outside_load_window", "params": {"view": "view_order_margins"}}

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json=refusal) if request.method == "POST" else _ROWS

    why, _sent = _reads(answer, "provisioning")
    assert why is None


def test_a_read_answered_no_rows_fails_the_demo():
    why, _sent = _reads(lambda _r: httpx.Response(200, json={"data": {"sql": []}}))
    assert why is not None and "no rows" in why


def test_errors_in_an_answer_of_200_fail_the_demo():
    why, _sent = _reads(lambda _r: httpx.Response(200, json={"errors": [{"message": "no"}]}))
    assert why is not None and "no" in why


def _explorers_own(request: httpx.Request) -> bool:
    return request.url.path.endswith("openapi.json") or b"__schema" in request.content


def test_every_demo_running_stores_has_a_read_to_make():
    unread = [
        d.parent.name
        for d in _NAMED.glob("*/docker-compose.run.yml")
        if yaml.safe_load((d.parent / "demo.yaml").read_text()).get("published") is True
        and not [
            r
            for r in _reads(lambda _r: httpx.Response(500), d.parent.name)[1]
            if r.url.path.startswith("/data/") and not _explorers_own(r)
        ]
    ]
    assert unread == []


def test_a_demo_that_runs_no_stores_is_walked_too():
    """The deploy walks every published demo; those with no stores of their own were not read here."""
    assert not (_NAMED / "worldcup" / "docker-compose.run.yml").exists()
    why, sent = _reads(lambda _r: httpx.Response(500, text="broken"), "worldcup")
    assert why is not None and "answered 500" in why
    assert sent


def test_each_regions_demo_is_opened_on_a_node_of_its_visitors_region(tmp_path, monkeypatch):
    """REQ-2068: as the cloud runs them -- a node per visitor region, each on a data directory of
    its own -- and no node of a headless region."""
    from provisa.api import demo_template_prepare as prepare
    from provisa.core.demo_image import StagedDemos

    bundles = tmp_path / "data" / "demo-bundles"
    for name in ("retail", "banking"):
        version = bundles / name / "1-aaaa"
        version.mkdir(parents=True)
        (version / "demo.yaml").write_text((_NAMED / name / "demo.yaml").read_text())
    StagedDemos("c" * 40, {"retail": "1-aaaa", "banking": "1-aaaa"}).write(bundles)
    opened = []
    monkeypatch.setattr(
        prepare,
        "_open_and_read",
        lambda work, demos, _sql, _t, *, region: opened.append((work.name, demos, region)),
    )
    prepare.open_every_regions_demo(tmp_path, ["retail", "banking"], tmp_path / "init.sql", 60)
    assert opened == [
        ("regions-us", ["retail"], "us"),
        ("regions-warehouse", ["banking"], "warehouse"),
    ]
    assert (tmp_path / "regions-us" / "data" / "demo-bundles" / "demo-image.json").is_file()


def test_a_regions_node_is_given_a_store_for_every_region_its_config_declares(
    tmp_path, monkeypatch
):
    from provisa.api import demo_template_prepare as prepare

    asked = []

    def _databases(_url, regions):
        asked.extend(regions)
        return {f"PROVISA_DEMO_{r.upper()}_PG_URL": f"postgresql://h/{r}_store" for r in regions}

    monkeypatch.setattr(prepare, "_region_databases", _databases)
    env = prepare._regions_tier_env(tmp_path, "postgresql://h/provisa", "us", "redis://r/0")
    prepare._config(tmp_path)  # the sandbox tier's, which _tier writes after: a file of its own
    written = Path(env["PROVISA_CONFIG"]).read_text()
    named = set(re.findall(r"\$\{env:(\w+)\}", written))
    assert named - set(env) == {"PROVISA_DATA_DIR"}  # the tier's own, _tier sets it
    assert env["PROVISA_REGION"] == "us"
    assert {"eu", "us"} <= set(asked)
    assert yaml.safe_load(written)["auth"]["provider"] == "basic"
