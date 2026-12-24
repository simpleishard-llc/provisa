# Copyright (c) 2026 Kenneth Stott
# Canary: 0e9ece43-4f7b-47f5-898f-22828ba014f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Prepare every demo template for the demo image, inside the app image, and export each (REQ-2006).

Run by the build job (scripts/demo_image.py prepare) in the app image the demo image is built from,
so the templates are prepared and exported by the very code that imports them:

    python -m provisa.api.demo_template_prepare prepare <work> --demos a,b --init-sql FILE --out DIR
    python -m provisa.api.demo_template_prepare open <work> --demos a,b --init-sql FILE
    python -m provisa.api.demo_template_prepare open-regions <work> --demos c,d --init-sql FILE

``<work>/data/demo-bundles`` holds the staged bundles with their record, each bundle's stores up
and its ``stores.env`` written (scripts/demo_stores.py up-all, run by the build job beside this).
A sandbox tier is started on a throwaway embedded control plane under ``<work>`` -- the tier's own
preparation (provisa.api.demo_templates), nothing of its own -- and each demo's status is asked
until every template is ready. A template that fails to prepare fails the run by name, and so the
job and the image; so do the templates not ready when none has changed state for ``--timeout``
seconds. How long all of them take together is bounded by the job's own limit only. A view whose last
refresh failed is waited for until it is refreshed (:func:`settle_views`); one still recorded so
fails the run by name. The tier is then stopped, so its DuckDB stores are closed, and each template
is exported into ``DIR/<demo>`` (provisa.core.template_export).

``open`` runs in the demo image once it is built: the tier starts on a fresh control plane, imports
every template the image holds, and a sandbox of every demo is opened and closed again in turn, so
no more than ``sandbox.max_concurrent`` are open at once; a demo that is not ready on its first
status, or whose open or close is refused, fails the run by name.

``open-regions`` runs there too, for the demos whose demo.yaml names regions (REQ-2068): as the
cloud's regions tier runs them, one tier node of each demo's visitor region under that tier's own
deployment config (config/provisa-sandbox-regions.yaml), a PostgreSQL store per region and no node
of any other region. The node lands each template from its bundle's region seeds, and a sandbox of
each is opened and read, so a seed that lacks what no node there can build fails the run by name.
"""

# Requirements: REQ-2006, REQ-2068

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import yaml

from provisa.api.demo_tier_watch import FROZE, TierWatch
from provisa.core.demo_image import TEMPLATES_ENV, StagedDemos
from provisa.core.fake_redis_server import FakeRedisServer

#: How much of the tier's log a failed run shows.
_LOG_TAIL = 200
#: Where each record of the tier's log begins; the lines of a traceback begin with no level.
_RECORD = re.compile(r"^(?=(?:DEBUG|INFO|WARNING|ERROR|CRITICAL):\s)", re.MULTILINE)
#: How long a run waits with no template changing state: the slowest single template of release run
#: 51239177390, provisioning, took 10 minutes to build.
_STALL_S = 900.0
#: How often an open waiting for a place asks the tier's status again.
_PLACE_POLL_S = 5.0
#: The refusals a demo's status gives that end its preparation: it failed. A demo image's tier
#: that did not import a template refuses it for good (demo_templates.refuse_not_prepared).
_FAILED = ("sandbox.demo_failed", "sandbox.demo_stores_failed", "sandbox.demo_not_prepared")


class PrepareError(Exception):
    """A template could not be prepared or exported; the message names it."""


def _control_plane(work: Path, init_sql: Path) -> tuple[str, str, str]:
    """A throwaway embedded control plane under ``work``: its host, port and URL."""
    try:
        out = subprocess.run(
            [
                sys.executable,
                "-m",
                "provisa.core.control_plane_pg",
                "start",
                str(work / "cp"),
                "--init-sql",
                str(init_sql),
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except subprocess.CalledProcessError as e:
        raise PrepareError(
            f"control_plane_pg start exited {e.returncode}: {e.stderr.strip() or '(no stderr)'}"
        ) from e
    found = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    url = (
        f"postgresql+psycopg://provisa:{found['PG_PASSWORD']}@/provisa"
        f"?host={found['PG_HOST']}&port={found['PG_PORT']}"
    )
    return found["PG_HOST"], found["PG_PORT"], url


#: The tiers' auth: a visitor's token is read only by a configured provider.
_AUTH = {
    "provider": "basic",
    "jwt_secret": "demo-image-prepare-only-secret-not-a-deployment",
    "assignments_source": "provisa",
}
#: The regions tier's deployment config, as the cloud's regions nodes run it (REQ-2068).
_REGIONS_CONFIG = Path(__file__).resolve().parents[2] / "config" / "provisa-sandbox-regions.yaml"


def _config(work: Path) -> Path:
    """The tier's deployment config: a duckdb tier of many orgs, as the sandbox tier runs."""
    path = work / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "federation_engine": "duckdb",
                "multitenancy": True,
                "auth": _AUTH,
                "naming": {"domain_prefix": False, "rules": []},
                "cache": {"enabled": False},
                "domains": [{"id": "ops", "description": "the demo image build's own"}],
                "roles": [],
                "sources": [],
                "tables": [],
            }
        )
    )
    return path


def _ports(count: int) -> list[int]:
    from provisa.core.port_lease import lease_ports

    return lease_ports(count)


def _tail(log: Path) -> str:
    return "\n".join(log.read_text(errors="replace").splitlines()[-_LOG_TAIL:])


def _errors_logged(log: Path, at: int) -> str:
    """The errors the tier has logged in ``log`` since byte ``at``, each record whole, its traceback
    with it. A request answered 500 says only the type of what was raised; the tail a failed run
    ends with holds what the tier logged last, long after a demo refused among the first."""
    with log.open("rb") as held:
        held.seek(at)
        said = held.read().decode(errors="replace")
    records = _RECORD.split(said)
    errors = [record for record in records if record.startswith(("ERROR:", "CRITICAL:"))]
    return "".join(errors) or "the tier logged no error meanwhile\n"


def _states(base: str, demos: list[str]) -> dict[str, str]:
    """Each demo's template state as its status says; a refusal that ends it is ``failed: why``."""
    states = {}
    for name in demos:
        answer = httpx.get(f"{base}/public/demos/{name}/status", timeout=60)
        body = answer.json()
        if answer.status_code == 200:
            states[name] = body["state"]
            continue
        code = body.get("code")
        if code in _FAILED:
            states[name] = f"failed: {code}: {body.get('detail')}"
        else:
            states[name] = f"waiting ({answer.status_code} {code})"
    return states


def _region_databases(url: str, regions: list[str]) -> dict[str, str]:
    """A database of its own for each of ``regions`` beside the control plane at ``url``, as its
    PostgreSQL store; the variable the regions tier's config reads each one's URL from."""
    from sqlalchemy import create_engine, make_url, text

    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            for region in regions:
                conn.execute(text(f'CREATE DATABASE "{region}_store"'))
    finally:
        engine.dispose()
    return {
        f"PROVISA_DEMO_{region.upper()}_PG_URL": make_url(url)
        .set(database=f"{region}_store")
        .render_as_string(hide_password=False)
        for region in regions
    }


def _regions_tier_env(work: Path, url: str, region: str, redis_url: str) -> dict[str, str]:
    """What a regions tier's node of ``region`` runs with beside a sandbox tier's environment
    (packaging/linux/first-launch.sh provisa-sandbox-regions): its config, its region, each
    region's store and the cache store every region names."""
    config = yaml.safe_load(_REGIONS_CONFIG.read_text())
    config["auth"] = _AUTH
    path = work / "regions-config.yaml"  # beside the sandbox tier's own, which _config writes
    path.write_text(yaml.safe_dump(config))
    return {
        "PROVISA_CONFIG": str(path),
        "ORG_ID": "sbxrtier",
        "PROVISA_REGION": region,
        "PROVISA_LOGS_ALLOWED_ROOTS": str(work / "data" / "demo-bundles"),
        "REDIS_URL": redis_url,
        **_region_databases(url, [r["id"] for r in config["regions"]]),
    }


@contextlib.contextmanager
def _tier(
    work: Path,
    demos: list[str],
    url: str,
    host: str,
    port: str,
    *,
    from_image: bool,
    regions_env: dict[str, str] | None = None,
):
    """A sandbox tier serving ``demos`` from ``work/data`` on the control plane at ``url``, as a
    process of its own, stopped on leaving: its base URL, process and log. ``from_image``: it
    imports the templates the demo image holds (``PROVISA_DEMO_TEMPLATES``, which the image sets);
    otherwise it prepares them itself. ``regions_env``: it is a regions tier's node,
    run with that besides (:func:`_regions_tier_env`), which lands its templates from their
    bundles' region seeds, in the demo image too."""
    data = work / "data"
    if not (data / "demo-bundles").is_dir():
        raise PrepareError(f"{data / 'demo-bundles'} holds no staged bundles")
    http, flight, grpc, pgwire, bolt = _ports(5)
    env = {
        **os.environ,
        "ORG_ID": "demoimage",
        "PROVISA_CONFIG": str(_config(work)),
        "PROVISA_ENGINE": "duckdb",
        "PROVISA_SANDBOX_TIER": "true",
        # A demo named more than once is opened that many times, and served once.
        "PROVISA_DEMO_BUNDLES": ",".join(dict.fromkeys(demos)),
        "PROVISA_DATA_DIR": str(data),
        "PROVISA_REDIS_EMBEDDED": "1",
        "TENANT_DATABASE_URL": url,
        "PLATFORM_DATABASE_URL": url,
        "PG_HOST": host,
        "PG_PORT": port,
        "FLIGHT_PORT": str(flight),
        "GRPC_PORT": str(grpc),
        "PROVISA_PGWIRE_PORT": str(pgwire),
        "PROVISA_BOLT_PORT": str(bolt),
        "OTEL_SDK_DISABLED": "true",
    }
    if regions_env is not None:
        env.update(regions_env)
    if from_image:
        if not env.get(TEMPLATES_ENV):
            raise PrepareError(f"{TEMPLATES_ENV} is not set: this is not the demo image")
    else:
        # The templates are what this run makes: it imports none.
        env.pop(TEMPLATES_ENV, None)
    log = work / ("open.log" if from_image else "prepare.log")
    with log.open("w") as out:
        tier = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(http),
            ],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        yield f"http://127.0.0.1:{http}", tier, log
    finally:
        tier.terminate()
        tier.wait(timeout=120)


def _wait_ready(
    base: str, tier: subprocess.Popen, log: Path, demos: list[str], timeout: float
) -> None:
    """Wait until every template of ``demos`` is ready; refused by name when one fails, the tier
    exits, or no template has changed state for ``timeout`` seconds. An ask the tier does not
    answer is no change: each template keeps the state it was last said to be in."""
    states = dict.fromkeys(demos, "the tier is starting")
    since = dict.fromkeys(demos, time.monotonic())
    print(f"templates: {states}", flush=True)
    while True:
        if tier.poll() is not None:
            raise PrepareError(f"the tier exited ({tier.returncode}):\n{_tail(log)}")
        unanswered = None
        try:
            said = _states(base, demos)
        except httpx.TransportError as lost:
            # Not listening yet, or too busy to answer: its exit and the stall end the wait.
            unanswered = lost
            said = states
        now = time.monotonic()
        changed = [name for name in demos if said[name] != states[name]]
        if changed:
            since.update(dict.fromkeys(changed, now))
            states = said
            print(f"templates: {states}", flush=True)
        failed = {name: state for name, state in states.items() if state.startswith("failed")}
        if failed:
            raise PrepareError(
                "templates failed: "
                + "; ".join(f"{name}: {state}" for name, state in sorted(failed.items()))
                + f"\n{_tail(log)}"
            )
        if all(state == "ready" for state in states.values()):
            return
        if now - max(since.values()) >= timeout:
            waiting = "; ".join(
                f"{name}: {state} for {now - since[name]:.0f}s"
                for name, state in sorted(states.items())
                if state != "ready"
            )
            silent = "" if unanswered is None else f" (the tier is not answering: {unanswered!r})"
            raise PrepareError(
                f"no template changed state in {timeout:.0f}s{silent}; not ready: {waiting}"
                f"\n{_tail(log)}"
            )
        time.sleep(5)


def prepare(work: Path, demos: list[str], init_sql: Path, out: Path, timeout: float) -> None:
    """Prepare every template of ``demos`` with the tier's own preparation on a throwaway control
    plane, stop the tier (closing its stores), and export each into ``out/<demo>``."""
    host, port, url = _control_plane(work, init_sql)
    try:
        with _tier(work, demos, url, host, port, from_image=False) as (base, tier, log):
            _wait_ready(base, tier, log, demos, timeout)
            asyncio.run(settle_views(url, demos, work / "data", timeout))
        asyncio.run(export_all(url, demos, work / "data", out))
    finally:
        _stop_control_plane(work)


async def _views_left(platform, tenant, org_id: str, directory: Path) -> list[str]:
    """Why template ``org_id`` of the demo at ``directory`` is not exported: each of its views whose
    last refresh failed or has not ended (template_export.views_unsettled), and each bitemporal one
    no finished build of is recorded (demo_replicas.unbuilt_logs)."""
    from provisa.api.demo_replicas import unbuilt_logs
    from provisa.api.demo_templates import portable_seed
    from provisa.core.database import Database
    from provisa.core.environments import org_schema
    from provisa.core.template_export import views_unsettled

    failed, under_way = await views_unsettled(platform, tenant, org_id)
    state = Database(tenant.engine, name="org-state", search_path=org_schema(org_id), holds="state")
    never = await unbuilt_logs(state, portable_seed(org_id, directory))
    return [*failed, *under_way, *(f"{mv_id}: no finished build recorded" for mv_id in never)]


async def settle_views(
    url: str,
    demos: list[str],
    data: Path,
    timeout: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Wait, before the tier on the data directory ``data`` is stopped, until every view of every
    template of ``demos`` is left as a sandbox is to be given it (:func:`_views_left`): the tier's
    own loop refreshes each again when what it reads next lands, or at its next poll. The views
    left after ``timeout`` seconds fail the run by name: a template is not exported with one."""
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.org_ids import TEMPLATE_PREFIX

    bundles = data / "demo-bundles"
    versions = StagedDemos.read(bundles).demos
    engine = create_engine_from_url(url)
    deadline = clock() + timeout
    said: list[str] = []
    try:
        platform = Database(engine, name="admin")
        tenant = Database(engine, name="tenant")
        while True:
            left = []
            for name in demos:
                views = await _views_left(
                    platform, tenant, f"{TEMPLATE_PREFIX}{name}", bundles / name / versions[name]
                )
                left.extend(f"{name}: {view}" for view in views)
            if not left:
                return
            if clock() >= deadline:
                raise PrepareError(
                    f"templates hold views not refreshed in {timeout:.0f}s: {'; '.join(left)}"
                )
            if left != said:
                said = left
                print(f"templates: waiting on views: {'; '.join(left)}", flush=True)
            await sleep(_PLACE_POLL_S)
    finally:
        engine.dispose()


def open_every_demo(work: Path, demos: list[str], init_sql: Path, timeout: float) -> None:
    """In the demo image: start the tier on a fresh control plane, as a node does, and open a
    sandbox of every demo. Each template must be ready on the first status asked (imported at the
    start, never prepared here), each open must answer with its visitor's token, and each demo must
    answer its visitor's walk through its tour (:func:`read_stores`)."""
    _open_and_read(work, demos, init_sql, timeout, region=None)


def open_every_regions_demo(work: Path, demos: list[str], init_sql: Path, timeout: float) -> None:
    """In the demo image: each of ``demos``, whose models select regions, opened and read on a
    regions tier node of its visitor region (REQ-2068), each region's node on a fresh control plane
    and data directory of its own, ``<work>/regions-<region>``, one after another."""
    from provisa.api.demo_region_seed import visitor_region

    bundles = work / "data" / "demo-bundles"
    versions = StagedDemos.read(bundles).demos
    by_region: dict[str, list[str]] = {}
    for name in demos:
        by_region.setdefault(visitor_region(bundles / name / versions[name]), []).append(name)
    for region, served in by_region.items():
        node = work / f"regions-{region}"
        shutil.copytree(bundles, node / "data" / "demo-bundles")
        _open_and_read(node, served, init_sql, timeout, region=region)


def _open_and_read(
    work: Path, demos: list[str], init_sql: Path, timeout: float, *, region: str | None
) -> None:
    """A sandbox of each of ``demos`` opened and its stores read on one tier in ``work`` on a fresh
    control plane: the sandbox tier, or the regions tier's node of ``region``."""
    host, port, url = _control_plane(work, init_sql)
    redis = None
    regions_env = None
    try:
        if region is not None:
            redis = FakeRedisServer()
            regions_env = _regions_tier_env(work, url, region, redis.url)
        with _tier(work, demos, url, host, port, from_image=True, regions_env=regions_env) as (
            base,
            tier,
            log,
        ):
            _wait_ready(base, tier, log, demos, timeout)
            bundles = work / "data" / "demo-bundles"
            versions = StagedDemos.read(bundles).demos
            directories = {name: bundles / name / versions[name] for name in demos}
            with TierWatch(base, tier, work / FROZE), tier_client(base) as client:
                try:
                    failed = open_each(
                        client,
                        demos,
                        timeout,
                        read=lambda name, visitor: read_stores(client, directories[name], visitor),
                        log=log,
                    )
                except httpx.TransportError as lost:
                    raise PrepareError(_lost(lost, tier, log)) from lost
            if failed:
                raise PrepareError("demos not opened: " + "; ".join(failed) + f"\n{_tail(log)}")
    finally:
        if redis is not None:
            redis.stop()
        _stop_control_plane(work)


def tier_client(base: str) -> httpx.Client:
    """A client of the tier at ``base`` that sends each request on a connection of its own. The
    server closes a connection once a request on it raised, after its 500 is sent: the next request
    sent on that connection is dropped unanswered, so a demo refused by a 500 ended the run as
    "Server disconnected", unnamed, with the demos after it never opened (Docker Image run
    49190164019)."""
    return httpx.Client(base_url=base, limits=httpx.Limits(max_keepalive_connections=0))


def _lost(lost: httpx.TransportError, tier: subprocess.Popen, log: Path) -> str:
    """Why a run ends on a request the tier did not answer: the request, whether the tier had
    exited and with what code, and its log's tail."""
    code = tier.poll()
    state = "the tier is still running" if code is None else f"the tier exited ({code})"
    request = lost.request
    return f"{request.method} {request.url.path}: {lost!r}; {state}:\n{_tail(log)}"


def _wait_for_place(
    client: httpx.Client,
    name: str,
    timeout: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> str | None:
    """Wait until the tier has a place free for ``name``'s sandbox, as its status says; None when
    one is free, else why not. A sandbox this run closed holds its place until the tier's reaper
    deletes it, ``CLOSE_GRACE_S`` after its close, at the reaper's next minute (REQ-2065)."""
    deadline = clock() + timeout
    while True:
        answer = client.get(f"/public/demos/{name}/status", timeout=60)
        if answer.status_code != 200:
            return f"status {answer.status_code} {answer.text[:500]}"
        if answer.json()["places_free"] > 0:
            return None
        if clock() > deadline:
            return f"no place free in {timeout:.0f}s"
        sleep(_PLACE_POLL_S)


def read_stores(
    client: httpx.Client,
    directory: Path,
    visitor: dict[str, str],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Walk the tour of the demo at ``directory`` in its visitor's open sandbox, as the cloud
    deploy walks it (:mod:`provisa.api.demo_walk`): None when every step is answered, else each
    that is not and why. An open alone reads no live source: every demo opened here while
    affirmation and agentdata, imported from the same image, refused every read on
    cloud.provisa.dev (2026-12-12). A materialized view read outside its window is answered by the
    refusal naming it, as its page shows (REQ-2066)."""
    from provisa.api.demo_walk import StepFailed, Unanswered, Walk, all_roles

    try:
        roles = all_roles(client, visitor)
        Walk(client, visitor, roles, StepFailed, any_window=True, clock=clock, sleep=sleep).run(
            directory
        )
    except (StepFailed, Unanswered) as failed:
        return str(failed)
    return None


def open_each(
    client: httpx.Client,
    demos: list[str],
    timeout: float,
    *,
    read: Callable[[str, dict[str, str]], str | None] = lambda _name, _visitor: None,
    log: Path | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Open a visitor's sandbox of each demo in turn through the public route, then close it
    through the route its visitor's tab closes it with (``POST /sandboxes/closing``, REQ-2065),
    so the run never holds more than ``sandbox.max_concurrent`` places: each open first waits for
    a place free (:func:`_wait_for_place`). The failures, each ``<demo>: <why>``; an open refused
    for want of a place is one. ``read`` reads the open sandbox of a demo with its visitor's
    headers: why it could not, a failure too, or None. ``log``: the tier's log, of which the errors
    logged while a demo that failed was opened and read are printed as it fails."""
    failed = []
    for name in demos:
        why = _wait_for_place(client, name, timeout, clock, sleep)
        if why is not None:
            failed.append(f"{name}: {why}")
            continue
        at = 0 if log is None else log.stat().st_size
        refused = _open_read_close(client, name, read)
        if refused and log is not None:
            print(
                f"demo {name}: failed: {'; '.join(refused)}; the errors the tier logged "
                f"meanwhile:\n{_errors_logged(log, at)}",
                flush=True,
            )
        failed.extend(f"{name}: {why}" for why in refused)
    return failed


def _open_read_close(
    client: httpx.Client, name: str, read: Callable[[str, dict[str, str]], str | None]
) -> list[str]:
    """One demo of :func:`open_each`, opened, read and closed: each thing refused, and why."""
    answer = client.post(f"/public/demos/{name}", timeout=300)
    opened = answer.json() if answer.status_code == 200 else {}
    if not opened.get("token"):
        return [f"{answer.status_code} {answer.text[:500]}"]
    print(f"demo {name}: opened", flush=True)
    visitor = {"Authorization": f"Bearer {opened['token']}", "X-Org-Provisa": opened["org_id"]}
    refused = []
    why = read(name, visitor)
    if why is not None:
        refused.append(why)
    closed = client.post("/sandboxes/closing", headers=visitor, timeout=60)
    if closed.status_code != 204:
        refused.append(f"close answered {closed.status_code} {closed.text[:500]}")
    return refused


def _stop_control_plane(work: Path) -> None:
    subprocess.run(
        [sys.executable, "-m", "provisa.core.control_plane_pg", "stop", str(work / "cp")],
        check=True,
    )


async def record_held(platform, org_id: str, folder: Path) -> dict[str, dict[str, int]]:
    """Record the rows template ``org_id``'s store in ``folder`` holds now, with its tier stopped,
    as the rows its readiness record says (demo_templates.record_ready): what the export carries
    and the importing tier checks its store against (demo_templates.warm_ready). A template's
    runtime keeps writing its store after it is recorded ready, until its tier stops -- a live
    topic lands on, a replica the template does not wait for is built -- so the counts recorded
    at ready are not the store exported. Refused by name for a template never recorded ready.
    The counts recorded."""
    from sqlalchemy import update

    from provisa.api.demo_replicas import store_counts_at
    from provisa.core.schema_admin import demo_template_readiness

    counts = await asyncio.to_thread(store_counts_at, str(folder / "materialize.duckdb"), org_id)
    async with platform.acquire() as conn:
        done = await conn.execute_core(
            update(demo_template_readiness)
            .where(demo_template_readiness.c.template_org == org_id)
            .values(replicas=counts["replicas"], views=counts["views"])
        )
    if done.rowcount != 1:
        raise PrepareError(f"template {org_id} was never recorded ready")
    return counts


async def export_all(url: str, demos: list[str], data: Path, out: Path) -> list[str]:
    """Export the template of each of ``demos`` from the control plane at ``url`` and the tier's
    data directory ``data`` into ``out/<demo>``; the demos exported. Each is first written free of
    this machine's addresses (demo_templates.portable_seed), and an export that still holds one is
    refused, naming where: the node that imports it has its stores elsewhere."""
    from provisa.api.demo_addresses import left_behind, settle
    from provisa.api.demo_templates import portable_seed
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.demo_bundles import stores_env
    from provisa.core.org_ids import TEMPLATE_PREFIX
    from provisa.core.template_export import TemplateExportError, export_template

    engine = create_engine_from_url(url)
    try:
        platform = Database(engine, name="admin")
        tenant = Database(engine, name="tenant")
        out.mkdir(parents=True, exist_ok=False)
        bundles = data / "demo-bundles"
        versions = StagedDemos.read(bundles).demos
        kept: list[str] = []
        for name in demos:
            org_id = f"{TEMPLATE_PREFIX}{name}"
            folder = data / "orgs" / org_id
            directory = bundles / name / versions[name]
            if left := await _views_left(platform, tenant, org_id, directory):
                raise PrepareError(f"{name}: views not refreshed: {'; '.join(left)}")
            await record_held(platform, org_id, folder)
            await settle(platform, tenant, org_id, folder, portable_seed(org_id, directory))
            try:
                exported = await export_template(platform, tenant, org_id, folder, out / name)
            except TemplateExportError as refused:
                raise PrepareError(f"{name}: {refused}") from refused
            print(f"demo {name}: template exported ({exported.version})", flush=True)
            addressed, located = left_behind(out / name, stores_env(directory), directory)
            kept.extend(f"{name}: {where}" for where in addressed)
            for where in located:
                print(f"demo {name}: names its directory here: {where}", flush=True)
        if kept:
            raise PrepareError(
                "exported templates hold this machine's store addresses: " + "; ".join(kept)
            )
    finally:
        engine.dispose()
    return demos


# REQ-2006
_DESCRIPTION = "Prepare every demo template for the demo image, or open every demo in it."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "open", "open-regions"):
        c = sub.add_parser(command)
        c.add_argument("work", type=Path)
        c.add_argument("--demos", required=True, help="the demos, comma-separated")
        c.add_argument("--init-sql", type=Path, required=True)
        c.add_argument(
            "--timeout",
            type=float,
            default=_STALL_S,
            help="the longest wait, in seconds, with no template changing state; also for a view "
            "not refreshed, and when opening for a place",
        )
        if command == "prepare":
            c.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    demos = [name.strip() for name in args.demos.split(",") if name.strip()]
    if not demos:
        parser.error("--demos names no demo")
    try:
        if args.command == "prepare":
            prepare(args.work, demos, args.init_sql, args.out, args.timeout)
            print(f"prepared and exported {len(demos)} templates into {args.out}")
        elif args.command == "open-regions":
            open_every_regions_demo(args.work, demos, args.init_sql, args.timeout)
            print(f"opened all {len(demos)} regions demos from the demo image")
        else:
            open_every_demo(args.work, demos, args.init_sql, args.timeout)
            print(f"opened all {len(demos)} demos from the demo image")
    except PrepareError as failed:
        print(f"ERROR: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
