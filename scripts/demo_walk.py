# Copyright (c) 2026 Kenneth Stott
# Canary: 937e5d5b-9ea6-46c0-98d3-5e8a64a5d019
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A visitor's walk through a published demo's tour (REQ-2006), shared by the walk test
(tests/integration/test_sandbox_visitor_walk.py, one demo on a tier of its own) and the cloud
deploy (scripts/deploy-cloud.sh verify_sandbox_demos, every published demo through the site).

Each tour step that runs something is sent as the visitor, with the visitor's token, through the
transport its page uses, in the role, environment and time travel the steps before it chose (as
provisa-ui/src/tour/demoTour.ts sets them), and answers with rows (or, reading a materialized view
outside its read window, with the refusal naming it, as the page shows then); then each example
query the tour opens no tab of, as every role the visitor holds. A step answered
"still being built" fails at once: every dataset a demo reads is built into its template before
the template is ready (REQ-2006, amended 2026-11-30), so no read in a demo waits on a replica build.
The walk goes on past a step that fails and ends by naming every one that did.

    python -m scripts.demo_walk verify --site https://cloud.provisa.dev

opens every published demo through the site as a visitor does, walks its tour, closes it, and
exits 1 naming each demo and step that failed. ``--connect HOST:PORT`` sends every connection to the
site's host there instead (REQ-2421: a release walks a new coordinator on its private address, through
a tunnel, before the front door sends it anything), keeping the site's name for TLS and Host.
``--named DIR`` walks the demos, tours and example queries of that ``demo/named`` tree instead of
this checkout's: a release runs its tag's demos, not the checkout's (519 release check, 2026-12-20:
realcustomers, published on main after the tag, was walked and refused as no published demo).
"""

# Requirements: REQ-2006, REQ-2066, REQ-2083

from __future__ import annotations

import argparse
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import yaml

_REPO = Path(__file__).resolve().parents[1]
NAMED = _REPO / "demo" / "named"

#: The longest a step's request may take to answer.
STEP_TIMEOUT_S = 300.0
#: How long a step whose read is not answered yet is sent again: a demo's log files, first read on
#: their first query, land after the sandbox opens, and the visitor's page waits for them too.
STEP_RETRY_S = 300.0
#: The error code of a read that waited on a replica still being built (provisa/api/data/endpoint.py).
REPLICA_BUILDING = "data.replica_building"


class Unanswered(AssertionError):
    """A step's request was not answered as its page shows it."""


class StillBuilding(Unanswered):
    """A step's read waited on a replica still being built: never retried (REQ-2006)."""


class StepFailed(Exception):
    """A demo's step failed in the deploy's verify; its text names the step and why."""


def published_demos(named: Path = NAMED) -> list[str]:
    """The demos the site publishes (scripts/gen-site-demos.mjs): each demo.yaml with
    ``published: true``, by name."""
    return sorted(
        spec.parent.name
        for spec in named.glob("*/demo.yaml")
        if yaml.safe_load(spec.read_text()).get("published") is True
    )


def _still_building(resp: httpx.Response) -> bool:
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("code") == REPLICA_BUILDING:
        return True
    return "still being built" in resp.text


def answered(what: str, resp: httpx.Response, sql: str | None = None) -> tuple[str, Any]:
    """A step's request, answered as its page shows it: with rows, or a spec or schema -- or, for a
    step reading a materialized view outside its read window, the refusal naming that view, which
    is what the page shows then (REQ-2066; the provisioning tour's close step). Raises
    :class:`Unanswered` otherwise, :class:`StillBuilding` for a read that waited on a replica."""
    if _still_building(resp):
        raise StillBuilding(f"{what}: still being built: {resp.status_code} {resp.text[:2000]}")
    if resp.status_code == 503 and sql is not None:
        refused = resp.json()
        view = refused.get("params", {}).get("view")
        if refused.get("code") == "data.view_outside_load_window" and view and view in sql:
            return f"{what}: refused outside {view}'s read window", None
    if resp.status_code != 200:
        raise Unanswered(f"{what}: answered {resp.status_code}: {resp.text[:2000]}")
    body = resp.json()
    if isinstance(body, dict) and "data" in body:
        if body.get("errors"):
            raise Unanswered(f"{what}: errors: {resp.text[:2000]}")
        data = body["data"]
        if isinstance(data, list):  # a JSON:API document: its resources
            if not data:
                raise Unanswered(f"{what}: no rows: {resp.text[:2000]}")
            return f"{what}: {len(data)} rows", data
        if not (data and all(data.values())):
            raise Unanswered(f"{what}: no rows: {resp.text[:2000]}")
        counts = [len(v) if isinstance(v, list) else 1 for v in data.values()]
        return f"{what}: {sum(counts)} rows", data
    if not body:
        raise Unanswered(f"{what}: answered nothing: {resp.text[:2000]}")
    return f"{what}: {len(body) if isinstance(body, list) else 'answered'}", body


def all_roles(client: httpx.Client, token: dict[str, str]) -> str:
    """The visitor's "Role: All", as the page's role picker sends it (AuthContext.tsx): every role
    the visitor is assigned, those reaching only the control plane last, the rest by id."""
    me = client.get("/auth/me", headers=token, timeout=60)
    if me.status_code != 200:
        raise Unanswered(f"/auth/me: answered {me.status_code}: {me.text[:2000]}")
    assigned = {a["role_id"] for a in me.json()["assignments"]}
    listed = client.post(
        "/admin/graphql",
        json={"query": "{ roles { id capabilities } }"},
        headers=token,
        timeout=60,
    )
    if listed.status_code != 200 or listed.json().get("errors"):
        raise Unanswered(f"roles: answered {listed.status_code}: {listed.text[:2000]}")
    roles = [r for r in listed.json()["data"]["roles"] if r["id"] in assigned]
    if not roles:
        raise Unanswered(f"roles: none of {sorted(assigned)} listed: {listed.text[:2000]}")
    roles.sort(key=lambda r: ("cross_org" in r["capabilities"], r["id"]))
    return ",".join(r["id"] for r in roles)


class Walk:
    """The visitor's page state through the tour, as demoTour.ts keeps it: the page the tour is on,
    the role the app acts as (the header's picker), the SQL explorer's run-as role, the value an
    ``as_recorded_from`` step binds to the next statement's $1 (REQ-2083), and the environment
    every request after an ``env`` step is served from.

    ``fail`` turns the failed steps' text into what the walk raises: the walk test's carries the
    server's log, the deploy's is :class:`StepFailed`."""

    def __init__(
        self,
        client: httpx.Client,
        token: dict[str, str],
        roles: str,
        fail: Callable[[str], Exception],
        *,
        retry_s: float = STEP_RETRY_S,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.token = token
        self.app_role = roles
        self.all_roles = roles
        self.fail = fail
        self.retry_s = retry_s
        self.clock = clock
        self.sleep = sleep
        self.sql_role: str | None = None
        self.page: str | None = None
        self.env: str | None = None
        self.bound: list[str] = []
        self.answers: dict[str, list[dict]] = {}
        self.walked: list[str] = []
        self.failed: list[str] = []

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
        # Once a step was asked for as long as a demo's data may take to land, all of it has landed:
        # each step after it is asked once.
        deadline = self.clock() + (0 if self.failed else self.retry_s)
        while True:
            try:
                resp = self.client.request(
                    method,
                    path,
                    json=body,
                    headers=self.headers(sql=sql is not None),
                    timeout=STEP_TIMEOUT_S,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise self.fail(f"{what}: {exc!r}") from exc
            try:
                said, answer = answered(what, resp, sql)
                self.walked.append(said)
                return answer
            except StillBuilding as building:
                self.failed.append(str(building))
                return None
            except Unanswered as unanswered:
                if self.clock() >= deadline:
                    self.failed.append(str(unanswered))
                    return None
                self.sleep(5)

    def run(self, directory: Path) -> list[str]:
        from provisa.api.demo_warmup import _EXPLORERS, _is_subscription
        from provisa.core.demo import demo_tour, example_queries

        examples = {q["name"]: q["query"] for q in example_queries(directory)}
        toured: set[str] = set()
        self.walked, self.failed = [], []
        for step in demo_tour(directory):
            key = step["key"]
            if unbound := self._unbound(step):
                self.failed.append(f"{key}: {unbound}")
                continue
            self.choose(step)
            if "sql" in step:
                # A bound value goes with this statement alone, as the page sends it.
                body = {"sql": step["sql"], **({"params": self.bound} if self.bound else {})}
                self.bound = []
                answer = self.send(f"{key} (sql)", "POST", "/data/sql", body, sql=step["sql"])
                if answer is not None:  # None: refused outside a view's read window, or failed
                    self.answers[key] = answer["sql"]
            if step.get("mcp_connect"):
                # The explorer's Connect panel reads the MCP server's status; the agent's own
                # questions (mcp) are answered live by a model, so the walk sends none.
                self.send(f"{key} (mcp-connect)", "GET", "/admin/mcp-server", None)
            if "region" in step or step.get("purposes"):
                # The regions the page lists, as the visitor reads them: the Platform page's,
                # read-only in a sandbox (REQ-1922), or the org's, which Admin > Regions and
                # Federation's tab per region both read.
                path = (
                    "/admin/platform/regions"
                    if self.page == "/admin/platform"
                    else "/admin/regions"
                )
                self.send(f"{key} (regions)", "GET", path, None)
            if "cypher" in step:
                self.send(f"{key} (cypher)", "POST", "/data/cypher", {"query": step["cypher"]})
            if "example" in step and not _is_subscription(examples[step["example"]]):
                toured.add(step["example"])
                query = {"query": examples[step["example"]]}
                self.send(f"{key} (graphql)", "POST", "/data/graphql", query)
            for kind in ("api", "jsonapi"):
                if kind in step:
                    method, _, path = (
                        step[kind].partition(" ") if kind == "api" else ("GET", "", step[kind])
                    )
                    self.send(f"{key} ({kind})", method, path, None)
        self._open_examples(examples, toured)
        for method, path, body in _EXPLORERS:
            self.send(path, method, path, body)
        if self.failed:
            raise self.fail("\n".join(self.failed))
        return self.walked

    def _unbound(self, step: dict) -> str | None:
        """Why the value ``step`` binds from an earlier answer (REQ-2083) is not there, or None."""
        taken = step.get("as_recorded_from")
        if taken is None or len(self.answers.get(taken["step"], [])) > taken["row"]:
            return None
        return f"step {taken['step']} answered no row {taken['row']}"

    def _open_examples(self, examples: dict[str, str], toured: set[str]) -> None:
        """Each example query no step of the tour opens, as the GraphQL explorer offers them all in
        tabs the first time the demo is opened (REQ-2009): run as "Role: All" in the environment the
        sandbox opens in, whatever the tour chose."""
        from provisa.api.demo_warmup import _is_subscription

        self.app_role, self.env = self.all_roles, None
        for name, query in examples.items():
            if name not in toured and not _is_subscription(query):
                self.send(f"{name} (example)", "POST", "/data/graphql", {"query": query})


#: Refusals of an open that clear by themselves: the template not ready yet (it is built next once
#: asked for), the tier's VM starting, every place taken, and a template that failed to prepare,
#: which goes back on the build queue by itself after 2 minutes, at most 5 times (REQ-2006).
_OPEN_WAITS = frozenset(
    {
        "sandbox.demo_not_ready",
        "sandbox.starting",
        "sandbox.demo_starting",
        "sandbox.at_capacity",
        "sandbox.demo_failed",
    }
)
#: How long the deploy waits for every published demo's template, from the verify's start.
OPEN_DEADLINE_S = 3600.0
_OPEN_POLL_S = 10.0


def _code(resp: httpx.Response) -> str | None:
    try:
        body = resp.json()
    except ValueError:
        return None
    return body.get("code") if isinstance(body, dict) else None


def open_demo(
    client: httpx.Client,
    demo: str,
    deadline: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """A visitor's sandbox of ``demo``, opened through the public route once its template is
    ready, as the demos page opens it; :class:`StepFailed` when it is refused otherwise or is not
    open by ``deadline``."""
    while True:
        try:
            resp = client.post(f"/public/demos/{demo}", timeout=600)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise StepFailed(f"open: {exc!r}") from exc
        if resp.status_code == 200:
            return resp.json()
        if _code(resp) not in _OPEN_WAITS:
            raise StepFailed(f"open: answered {resp.status_code}: {resp.text[:600]}")
        if clock() > deadline:
            raise StepFailed(f"open: not open by the deadline; last: {resp.text[:600]}")
        sleep(_OPEN_POLL_S)


def _timed_open(
    client: httpx.Client,
    demo: str,
    deadline: float,
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> tuple[dict, float]:
    """``demo`` opened (:func:`open_demo`) and the seconds from its first open request to ready,
    the waits on its template included, as the visitor waits them."""
    started = clock()
    opened = open_demo(client, demo, deadline, clock=clock, sleep=sleep)
    return opened, clock() - started


def _close(client: httpx.Client, token: dict[str, str]) -> str | None:
    """What sandboxClosing.ts sends as the visitor's tab unloads: why it was refused, or None."""
    closed = client.post("/sandboxes/closing", headers=token, timeout=60)
    if closed.status_code != 204:
        return f"close: answered {closed.status_code}: {closed.text[:600]}"
    return None


def _token(opened: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {opened['token']}", "x-org-provisa": opened["org_id"]}


def verify_demo(
    client: httpx.Client,
    demo: str,
    deadline: float,
    named: Path = NAMED,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    times: dict[str, dict[str, float]] | None = None,
) -> list[str]:
    """``demo`` opened, its tour walked and closed again: the failures, each naming the step.

    Then it is opened a second time and closed, as the next visitor opens it. Each open's seconds
    to ready are printed and kept in ``times[demo]`` (``first``, ``second``). The second open is
    measured only: its refusal is printed, never a failure (soft-launch open times, 2026-12-22)."""
    opened, first = _timed_open(client, demo, deadline, clock=clock, sleep=sleep)
    token = _token(opened)
    measured = {"first": first}
    if times is not None:
        times[demo] = measured
    print(f"   {demo}: opened as {opened['org_id']}", flush=True)
    print(f"   {demo}: first open ready in {first:.1f} s", flush=True)
    failures: list[str] = []
    try:
        walk = Walk(client, token, all_roles(client, token), StepFailed, clock=clock, sleep=sleep)
        walked = walk.run(named / demo)
        print(f"   {demo}: {len(walked)} steps answered", flush=True)
    except (StepFailed, Unanswered) as failed:
        failures.append(str(failed))
    finally:
        if refused := _close(client, token):
            failures.append(refused)
    try:
        again, second = _timed_open(client, demo, deadline, clock=clock, sleep=sleep)
    except StepFailed as not_ready:
        print(f"   {demo}: second open not ready: {not_ready}", flush=True)
        return failures
    measured["second"] = second
    print(f"   {demo}: second open ready in {second:.1f} s", flush=True)
    if refused := _close(client, _token(again)):
        print(f"   {demo}: second open's {refused}", flush=True)
    return failures


def _slowest(times: dict[str, dict[str, float]], which: str) -> str:
    """The demo whose ``which`` open took longest, with its seconds; ``none`` when none opened."""
    taken = [(seconds[which], demo) for demo, seconds in times.items() if which in seconds]
    if not taken:
        return "none"
    seconds, demo = max(taken)
    return f"{demo} {seconds:.1f} s"


def verify(
    client: httpx.Client,
    demos: list[str],
    named: Path = NAMED,
    *,
    open_deadline_s: float = OPEN_DEADLINE_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Every demo of ``demos`` verified in turn (:func:`verify_demo`): each failure as
    ``<demo>: <step>: <why>``. The templates prepare beside one another, so one deadline from
    the start bounds the wait for all of them. Ends by printing the slowest first and second open."""
    deadline = clock() + open_deadline_s
    failures: list[str] = []
    times: dict[str, dict[str, float]] = {}
    for i, demo in enumerate(demos, 1):
        print(f"== demo {i}/{len(demos)}: {demo}", flush=True)
        try:
            failed = verify_demo(
                client, demo, deadline, named, clock=clock, sleep=sleep, times=times
            )
        except (StepFailed, httpx.TimeoutException, httpx.TransportError) as refused:
            failed = [str(refused)]
        for why in failed:
            print(f"   {demo}: FAILED {why[:300]}", flush=True)
        failures.extend(f"{demo}: {why}" for why in failed)
    print(
        f"== slowest open: first {_slowest(times, 'first')}, second {_slowest(times, 'second')}",
        flush=True,
    )
    return failures


def connect_through(host: str, address: str) -> None:
    """Every connection this process makes to ``host`` made to ``address`` (``HOST:PORT``) instead.

    The name is resolved there, not changed: the URL, the TLS server name and the certificate check,
    and the Host header all stay the site's, as a visitor's are."""
    target, _, port = address.rpartition(":")
    resolve = socket.getaddrinfo

    def getaddrinfo(name: Any, service: Any, *args: Any, **kwargs: Any) -> Any:
        if name == host:
            return resolve(target, int(port), *args, **kwargs)
        return resolve(name, service, *args, **kwargs)

    socket.getaddrinfo = getaddrinfo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("verify", help="open, walk and close every published demo")
    check.add_argument("--site", required=True, help="the deployment's public address")
    check.add_argument("--open-deadline", type=float, default=OPEN_DEADLINE_S)
    check.add_argument(
        "--connect", help="HOST:PORT every connection to the site's host goes to instead"
    )
    check.add_argument(
        "--named",
        type=Path,
        default=NAMED,
        help="the demo/named tree of the code the site runs (default: this checkout's)",
    )
    args = parser.parse_args(argv)
    if args.connect:
        connect_through(httpx.URL(args.site).host, args.connect)
    demos = published_demos(args.named)
    if not demos:
        print(f"no published demo under {args.named}", file=sys.stderr)
        return 1
    with httpx.Client(base_url=args.site.rstrip("/")) as client:
        failures = verify(client, demos, args.named, open_deadline_s=args.open_deadline)
    if failures:
        print(f"{len(failures)} demo check(s) failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print(f"== every published demo ({len(demos)}) opened, answered its tour and closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
