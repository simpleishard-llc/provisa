# Copyright (c) 2026 Kenneth Stott
# Canary: 2b5583b2-cb26-4d8a-8033-878617f3ee04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the visitor's walk (scripts/demo_walk.py, which tests/integration/test_sandbox_visitor_walk.py
and the cloud deploy's verify walk) sends each step in
the role, environment and time travel the steps before it chose, as provisa-ui/src/tour/demoTour.ts
sets them: a role picked on the SQL explorer is its run-as and reaches only its statements, one
picked elsewhere is the app's, a set of roles goes to the explorer, an environment reaches every
request after it, and time travel reaches only statements."""

# Requirements: REQ-2006, REQ-2066

from __future__ import annotations

import json

import httpx
import pytest

from scripts import demo_walk as walk_module
from tests.integration import test_sandbox_visitor_walk as walk_test

pytestmark = pytest.mark.unit

_TOKEN = {"Authorization": "Bearer t", "x-org-provisa": "sbx1"}


def _walk(client: httpx.Client | None = None) -> walk_module.Walk:
    return walk_module.Walk(client, _TOKEN, "analyst,sandbox", AssertionError)  # type: ignore[arg-type]


def test_the_first_request_acts_as_every_role_the_visitor_holds():
    walk = _walk()
    assert walk.headers(sql=True)["X-Provisa-Role"] == "analyst,sandbox"
    assert walk.headers(sql=False)["X-Provisa-Role"] == "analyst,sandbox"
    assert "x-provisa-env" not in walk.headers(sql=False)


def test_a_role_picked_on_the_sql_explorer_reaches_only_its_statements():
    walk = _walk()
    walk.choose({"key": "a", "route": "/sql", "role": "analyst"})
    assert walk.headers(sql=True)["X-Provisa-Role"] == "analyst"
    assert walk.headers(sql=False)["X-Provisa-Role"] == "analyst,sandbox"


def test_a_role_picked_elsewhere_is_the_app_s_and_all_is_every_role():
    walk = _walk()
    walk.choose({"key": "a", "route": "/graphql", "role": "analyst"})
    assert walk.headers(sql=False)["X-Provisa-Role"] == "analyst"
    assert walk.headers(sql=True)["X-Provisa-Role"] == "analyst"
    walk.choose({"key": "b", "role": "all"})
    assert walk.headers(sql=False)["X-Provisa-Role"] == "analyst,sandbox"


def test_a_set_of_roles_is_the_sql_explorer_s_run_as():
    walk = _walk()
    walk.choose({"key": "a", "route": "/graphql", "role": "reviewer,region__eu"})
    assert walk.headers(sql=True)["X-Provisa-Role"] == "reviewer,region__eu"
    assert walk.headers(sql=False)["X-Provisa-Role"] == "analyst,sandbox"


def test_an_environment_reaches_every_request_after_it():
    walk = _walk()
    walk.choose({"key": "a", "env": "dev"})
    assert walk.headers(sql=True)["x-provisa-env"] == "dev"
    assert walk.headers(sql=False)["x-provisa-env"] == "dev"


def test_a_recorded_time_taken_from_an_answer_is_bound_and_no_request_carries_a_time_header():
    """REQ-2083: an as_recorded_from step binds an earlier answer's value to the next statement's
    $1 (its relation's argument, REQ-1163); no request sends a time header."""
    walk = _walk()
    walk.answers["earlier"] = [{"recorded_at": "2026-02-01T00:00:00Z"}]
    walk.choose(
        {"key": "b", "as_recorded_from": {"step": "earlier", "row": 0, "column": "recorded_at"}}
    )
    assert walk.bound == ["2026-02-01T00:00:00Z"]
    for sql in (True, False):
        assert not [h for h in walk.headers(sql=sql) if h.lower().startswith("x-provisa-as")]


def test_every_published_demo_is_a_parameter():
    assert walk_test.published_demos is walk_module.published_demos
    names = walk_module.published_demos()
    assert "testdata" in names and "weblogs" in names
    assert "retail" in names  # a regions-tier demo is walked like any other published one
    assert "banking" not in names and "perf" not in names  # published: false
    assert "groupexposure" in names  # published once its card was taken from its real answer


_CLOSE = 'SELECT c.category FROM "provisioning"."view_close_by_category" AS c'


def _refused(view: str) -> httpx.Response:
    return httpx.Response(
        503,
        json={
            "detail": f"the view {view!r} can be read only within its read window",
            "code": "data.view_outside_load_window",
            "params": {"view": view, "opens_at": "2026-10-20T02:00+00:00"},
        },
    )


def test_a_step_reading_a_view_outside_its_read_window_is_answered_by_the_refusal():
    """REQ-2066: outside its window the page shows the refusal naming the view (the provisioning
    tour's close step is written for it), so the walk takes it as the step's answer."""
    said, answer = walk_module.answered("close (sql)", _refused("view_close_by_category"), _CLOSE)
    assert answer is None
    assert said == "close (sql): refused outside view_close_by_category's read window"


def test_a_refusal_for_a_view_the_step_does_not_read_fails_it():
    with pytest.raises(AssertionError):
        walk_module.answered("close (sql)", _refused("view_order_margins"), _CLOSE)


def test_a_refusal_off_the_sql_explorer_fails_the_step():
    with pytest.raises(AssertionError):
        walk_module.answered("close (graphql)", _refused("view_close_by_category"))


def test_the_agentdata_tour_runs_a_step_the_walk_can_send():
    """The publish gate (demo-bundles.yml) refused agentdata, whose tour is pages and live agent
    questions: "agentdata's tour runs nothing". Its Connect step opens the explorer's panel, which
    reads the MCP server's status -- the one request of the tour the walk sends, as the page does."""
    sent: list[tuple[str, str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, str(request.url)))
        return httpx.Response(200, json={"enabled": True})

    client = httpx.Client(base_url="http://tier", transport=httpx.MockTransport(answer))
    walk = _walk(client)
    walked = walk.run(walk_module.NAMED / "agentdata")
    assert ("GET", "http://tier/admin/mcp-server") in sent
    assert any(line.startswith("agentdataConnect ") for line in walked), walked


def test_the_walk_s_tier_starts_on_the_cloud_tier_s_naming(tmp_path):
    """REQ-2400: the cloud's sandbox tier runs with domains off. The walk took that naming beside a
    domain of its own, every plain demo's tier refused its config at the start, and none was
    published from 2026-12-11 on (demo-bundles runs 48869682551 and 49226388105)."""
    from provisa.core.config_loader import parse_config

    config = tmp_path / "config.yaml"
    walk_test._cloud_tier_config(config)
    served = parse_config(config)
    assert served.naming.use_domains is False
    assert served.naming.domain_prefix is True


def test_the_walk_opens_each_example_query_the_tour_opens_no_tab_of(tmp_path):
    """REQ-2009: the GraphQL explorer offers every example query of the demo. Those no tour step
    opened were never run: insurance's read a column its source had stopped filling, and the walk
    passed. Each is run as every role the visitor holds, whatever the tour chose last."""
    (tmp_path / "queries").mkdir()
    (tmp_path / "queries" / "1-toured.graphql").write_text("{ toured { id } }")
    (tmp_path / "queries" / "2-other.graphql").write_text("{ other { id } }")
    (tmp_path / "queries" / "3-live.graphql").write_text("subscription { live { id } }")
    (tmp_path / "tour.yaml").write_text(
        "steps:\n"
        "- {key: a, route: /graphql, role: analyst, env: dev, example: 1-toured,"
        " target: x, title: t, body: b}\n"
    )
    asked: list[tuple[str, str, str | None]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/data/graphql":
            query = json.loads(request.content)["query"]
            if "__schema" in query:  # the GraphQL explorer's own, sent after the examples
                return httpx.Response(200, json={"data": {"__schema": {"queryType": {}}}})
            asked.append(
                (query, request.headers["X-Provisa-Role"], request.headers.get("x-provisa-env"))
            )
            return httpx.Response(200, json={"data": {"rows": [1] if "toured" in query else []}})
        return httpx.Response(200, json={"enabled": True})

    client = httpx.Client(base_url="http://tier", transport=httpx.MockTransport(answer))
    walk = walk_module.Walk(client, _TOKEN, "analyst,sandbox", AssertionError, retry_s=-1)
    with pytest.raises(AssertionError, match=r"2-other \(example\): no rows"):
        walk.run(tmp_path)
    assert asked == [
        ("{ toured { id } }", "analyst", "dev"),
        ("{ other { id } }", "analyst,sandbox", None),
    ]


def test_the_walk_goes_on_past_a_step_that_fails_and_names_every_one(tmp_path):
    """One run of a demo names all of it that does not answer. The first failed step was asked for
    as long as a demo's data may take to land, so each after it is asked once."""
    (tmp_path / "queries").mkdir()
    for name in ("1-empty", "2-full", "3-empty"):
        (tmp_path / "queries" / f"{name}.graphql").write_text(f"{{ {name[2:]}{name[0]} {{ id }} }}")
    (tmp_path / "tour.yaml").write_text(
        "steps:\n"
        "- {key: a, route: /sql, sql: SELECT 1, target: x, title: t, body: b}\n"
        "- {key: b, as_recorded_from: {step: a, row: 0, column: at}, sql: SELECT 2,"
        " target: x, title: t, body: b}\n"
    )
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/data/sql":
            asked.append(body["sql"])
            return httpx.Response(500, text="broken")
        if request.url.path == "/data/graphql":
            asked.append(body["query"])
            rows = [1] if "full" in body["query"] else []
            return httpx.Response(200, json={"data": {"rows": rows}})
        return httpx.Response(200, json={"enabled": True})

    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    client = httpx.Client(base_url="http://tier", transport=httpx.MockTransport(answer))
    walk = walk_module.Walk(
        client, _TOKEN, "r", AssertionError, retry_s=10, clock=lambda: now[0], sleep=sleep
    )
    with pytest.raises(AssertionError) as failed:
        walk.run(tmp_path)
    why = str(failed.value)
    assert "a (sql): answered 500" in why
    assert "b: step a answered no row 0" in why
    assert "1-empty (example): no rows" in why and "3-empty (example): no rows" in why
    assert "2-full" not in why
    assert "2-full (example): 1 rows" in walk.walked
    assert asked.count("SELECT 1") > 1 and "SELECT 2" not in asked
    assert asked.count("{ empty1 { id } }") == asked.count("{ empty3 { id } }") == 1
