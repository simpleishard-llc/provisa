# Copyright (c) 2026 Kenneth Stott
# Canary: 937e5d5b-9ea6-46c0-98d3-5e8a64a5d019
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The cloud deploy's walk of every published demo (REQ-2006; scripts/deploy-cloud.sh
verify_sandbox_demos), through the site as a visitor walks it (provisa/api/demo_walk.py).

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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import yaml

from provisa.api.demo_walk import (
    REPLICA_BUILDING,
    StepFailed,
    Unanswered,
    Walk,
    all_roles,
    answered,
)

_REPO = Path(__file__).resolve().parents[1]
NAMED = _REPO / "demo" / "named"

__all__ = [
    "REPLICA_BUILDING",
    "StepFailed",
    "Unanswered",
    "Walk",
    "all_roles",
    "answered",
    "published_demos",
    "verify",
]


def published_demos(named: Path = NAMED) -> list[str]:
    """The demos the site publishes (scripts/gen-site-demos.mjs): each demo.yaml with
    ``published: true``, by name."""
    return sorted(
        spec.parent.name
        for spec in named.glob("*/demo.yaml")
        if yaml.safe_load(spec.read_text()).get("published") is True
    )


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
    at_once: int = 1,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Every demo of ``demos`` verified (:func:`verify_demo`), ``at_once`` of them at a time and
    begun in order: each failure as
    ``<demo>: <step>: <why>``. The templates prepare beside one another, so one deadline from
    the start bounds the wait for all of them. Ends by printing the slowest first and second open."""
    deadline = clock() + open_deadline_s
    times: dict[str, dict[str, float]] = {}

    def verified(numbered: tuple[int, str]) -> list[str]:
        i, demo = numbered
        print(f"== demo {i}/{len(demos)}: {demo}", flush=True)
        try:
            failed = verify_demo(
                client, demo, deadline, named, clock=clock, sleep=sleep, times=times
            )
        except (StepFailed, httpx.TimeoutException, httpx.TransportError) as refused:
            failed = [str(refused)]
        for why in failed:
            print(f"   {demo}: FAILED {why[:300]}", flush=True)
        return [f"{demo}: {why}" for why in failed]

    with ThreadPoolExecutor(max_workers=at_once) as walkers:
        failures = [why for failed in walkers.map(verified, enumerate(demos, 1)) for why in failed]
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
    check.add_argument("--at-once", type=int, default=1, help="how many demos are walked at a time")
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
        failures = verify(
            client, demos, args.named, open_deadline_s=args.open_deadline, at_once=args.at_once
        )
    if failures:
        print(f"{len(failures)} demo check(s) failed:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print(f"== every published demo ({len(demos)}) opened, answered its tour and closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
