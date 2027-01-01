# Copyright (c) 2026 Kenneth Stott
# Canary: 76d8c1bd-7426-4405-9d41-9066883bbd41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SPA static file server with API reverse proxy.

Serves provisa-ui/dist/ on port 3000 and reverse-proxies API calls to the provisa
API container at http://provisa:8000, letting the React SPA use relative URLs.

API-vs-SPA routing is deterministic, driven by the browser's Sec-Fetch-Dest
signal rather than a maintained path allowlist: only a genuine top-level
navigation (Sec-Fetch-Dest: document) renders the SPA shell; every other request
is proxied to the API and its real status — including 404 — is surfaced. This
means an unrecognized API path can never silently masquerade as an HTML 200, and
SPA deep-link refreshes (e.g. /admin/overview) resolve correctly.
"""

# Requirements: REQ-057, REQ-058, REQ-559, REQ-1916

import importlib.util
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Mapping
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from provisa import sandbox_wake
from provisa.api.query_gate import QueryUiGate
from provisa.docs_site_path import DOCS_SITE

# REQ-1127: the pip wheel embeds the precompiled React UI at provisa/_ui/ so the delivery is
# self-contained (no npm/Node at runtime). Prefer that packaged directory; fall back to the
# repo-root static/ used by the Docker image and the dev tree. This is resource location
# (packaged vs source layout), not error-hiding — the chosen dir is used unconditionally.
_PACKAGED_UI = Path(__file__).resolve().parent / "_ui"
_REPO_STATIC = Path(__file__).resolve().parent.parent / "static"
STATIC_DIR = _PACKAGED_UI if _PACKAGED_UI.is_dir() else _REPO_STATIC

# API container reachable via Docker network hostname; override via env var.
# REQ-1226: in a cluster deploy every endpoint serves TLS, so the API listens
# HTTPS on 8000. The node compose overlay (first-launch.sh) sets PROVISA_API_URL
# to the https:// upstream on the UI service whenever it enables TLS; the desktop
# default stays plaintext. A plaintext http:// hop to a TLS port fails with
# httpx.ReadError, so the scheme must track the API's actual listener.
API_BASE_URL = os.environ.get("PROVISA_API_URL", "http://provisa:8000")
# TLS verification for the internal proxy leg keys off the resolved scheme, not a
# cert env var (the UI container mounts the node cert at a fixed path, not via
# PROVISA_TLS_CERT). This is an internal same-node container hop: the presented
# cert is the node's public wildcard (e.g. *.provisa.dev) or a self-signed node
# cert, neither of which can match the Docker service name "provisa", so TLS
# hostname verification is structurally impossible here. The node itself is the
# trust boundary (REQ-1226); verify is disabled only for this proxy leg — the
# browser->UI leg is unaffected.
_API_VERIFY = not API_BASE_URL.startswith("https://")
# REQ-2006: the sandbox tier -- one single-worker API process that alone opens the demo sandboxes'
# DuckDB files (provisa/api/sandbox_tier.py). A request for a sandbox-tier org, and a request to
# open a demo, is proxied there. Unset, there is no sandbox tier, and the API refuses a sandbox org
# by name.
SANDBOX_API_URL = os.environ.get("PROVISA_SANDBOX_API_URL")
# REQ-2006 (amended 2026-11-30): each template and each sandbox runs in its own process on the
# sandbox machine, started by its supervisor (provisa/sandbox_supervisor.py). Set, the UI server
# asks the supervisor at this address which port serves the org (starting its process when it has
# none) and reaches that process on the supervisor's host, in place of one tier address.
SANDBOX_SUPERVISOR_URL = os.environ.get("PROVISA_SANDBOX_SUPERVISOR_URL")
if SANDBOX_SUPERVISOR_URL is not None and SANDBOX_API_URL is not None:
    raise RuntimeError(
        "PROVISA_SANDBOX_SUPERVISOR_URL and PROVISA_SANDBOX_API_URL name two sandbox tiers; set one"
    )
# REQ-2068: the regions sandbox tier, which serves the demos whose models select regions and their
# sandboxes (an ``sbxr`` id). It runs a node per visitor region: PROVISA_SANDBOX_REGIONS_NODES
# names each node's API by its region (``us=https://...,warehouse=https://...``), and
# PROVISA_SANDBOX_REGIONS_DEMOS each demo's node (``retail=us,banking=warehouse``).


def _pairs(name: str) -> dict[str, str]:
    """``key=value`` pairs, comma-separated, from environment variable ``name``."""
    raw = os.environ.get(name, "")
    return dict(pair.split("=", 1) for pair in raw.split(",") if pair)


SANDBOX_REGIONS_NODES = _pairs("PROVISA_SANDBOX_REGIONS_NODES")
SANDBOX_REGIONS_DEMOS = _pairs("PROVISA_SANDBOX_REGIONS_DEMOS")
#: The API paths a demo sandbox is opened by (provisa/api/demo_sandbox_router.py): a visitor's,
#: with no sign-in, and a signed-in person's own.
DEMO_OPEN_PREFIXES = ("public/demos/", "sandboxes/")
#: What a sandbox's address is asked whether or not the sandbox is still there. The deployment's API
#: answers it from the control plane: sent to the sandbox's own process, as every other request on
#: that address is, it would start one for a sandbox that has ended (REQ-2006).
SANDBOX_ADDRESS_PREFIX = "public/sandboxes/"


async def _sandbox_starting(instance: str, base: str) -> Response:
    """The sandbox tier at ``base`` refused the connection: its VM is powered off (it stops itself
    when no sandbox has been used for a while) or still starting. It is started, and the visitor
    told to come back; a VM that cannot be started is a 502 naming why, in the log, and a tier
    that has refused for longer than a cold start takes has failed, and is said to have."""
    try:
        found = await sandbox_wake.wake(instance)
    except (httpx.HTTPError, RuntimeError):
        _log.exception("the sandbox tier's VM could not be started")
        return HTMLResponse("API unavailable", status_code=502)
    _log.warning("sandbox tier unreachable; its VM was %s", found)
    refusing = sandbox_wake.refused(base, found)
    if refusing >= sandbox_wake.FAILED_AFTER_S:
        _log.error("sandbox tier %s has refused connections for %.0fs", base, refusing)
        return JSONResponse(
            {
                "detail": "The demo server could not be started. Try again later.",
                "code": "sandbox.failed_to_start",
                "params": {},
            },
            status_code=503,
        )
    return JSONResponse(
        {
            "detail": "The demo server is starting. Try again in a minute or two.",
            "code": "sandbox.starting",
            "params": {},
        },
        status_code=503,
        headers={"Retry-After": "60"},
    )


class RegionUnrouted(Exception):  # REQ-2068
    """A regions sandbox, or a regions demo, whose region no regions-tier node serves
    (PROVISA_SANDBOX_REGIONS_NODES names none for it). Refused by name: the ordinary sandbox tier
    holds neither."""

    def __init__(self, region: str, what: str) -> None:
        self.region = region
        super().__init__(f"No regions-tier node serves region {region!r} ({what})")


class SandboxProcessRefused(Exception):  # REQ-2006
    """The sandbox supervisor could not give the org a process: its answer, passed on as it is."""

    def __init__(self, status: int, body: dict) -> None:
        self.status = status
        self.body = body
        super().__init__(f"sandbox supervisor answered {status}: {body}")


#: How long the supervisor's answer for an org is used before it is asked again: a stopped
#: process's port is reused by the next org started, so it is held briefly.
CHILD_ROUTE_TTL_S = 5.0
_child_routes: dict[str, tuple[str, float]] = {}


def _sandbox_org_of(full_path: str, org: str | None) -> str | None:
    """The sandbox-tier org whose process serves this request: the org it is for, or, opening a
    demo (``public/demos/<name>``, ``sandboxes/<name>``), the demo's template org."""
    from provisa.api.sandbox_tier import is_sandbox_tier_org, template_org_id

    if org is not None and is_sandbox_tier_org(org):
        return org
    for prefix in DEMO_OPEN_PREFIXES:
        if full_path.startswith(prefix):
            demo = full_path[len(prefix) :].split("/", 1)[0]
            # POST /sandboxes/closing and /sandboxes/queried are a sandbox's own, never an open.
            if demo and demo not in ("closing", "queried"):
                return template_org_id(demo)
    return None


def _child_base(port: int) -> str:
    assert SANDBOX_SUPERVISOR_URL is not None
    supervisor = httpx.URL(SANDBOX_SUPERVISOR_URL)
    return f"{supervisor.scheme}://{supervisor.host}:{port}"


async def child_base_for(org: str, *, opening: bool = False) -> str:
    """The address of the process serving sandbox-tier ``org``, from the supervisor. ``opening``:
    asked to open a demo from ``org``, its template's: the supervisor starts the process of the
    sandbox to open beside the template's when that is not ready."""
    held = _child_routes.get(org)
    if held is not None and held[1] > time.monotonic():
        return held[0]
    assert SANDBOX_SUPERVISOR_URL is not None
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(300.0, connect=UPSTREAM_CONNECT_TIMEOUT_S),
        verify=not SANDBOX_SUPERVISOR_URL.startswith("https://"),
    ) as client:
        answer = await client.put(
            f"{SANDBOX_SUPERVISOR_URL}/children/{org}", params={"opening": "1"} if opening else {}
        )
    if answer.status_code != 200:
        raise SandboxProcessRefused(answer.status_code, answer.json())
    base = _child_base(int(answer.json()["port"]))
    _child_routes[org] = (base, time.monotonic() + CHILD_ROUTE_TTL_S)
    return base


_STATUS_PREFIX = "public/demos/"
_STATUS_SUFFIX = "/status"


async def status_while_starting(method: str, full_path: str) -> Response | None:
    """A demo's status, asked while its template's process waits to start or is starting, is
    answered here: that process alone can answer it, and asking the supervisor for it would hold
    the ask until it is ready. Waiting in the start queue, it is refused as ``sandbox.demo_queued``
    with its place in line (REQ-2006: a visitor waiting for a demo slot sees their place in line);
    started, as ``sandbox.demo_not_ready``. None when the ask goes on to the process: it is ready,
    or not yet asked for, and started as any ask's is (:func:`child_base_for`). Each is a wait
    that passes, not a fault: none is logged."""
    if SANDBOX_SUPERVISOR_URL is None or method != "GET":
        return None
    if not (full_path.startswith(_STATUS_PREFIX) and full_path.endswith(_STATUS_SUFFIX)):
        return None
    demo = full_path[len(_STATUS_PREFIX) : -len(_STATUS_SUFFIX)]
    if not demo or "/" in demo or demo in SANDBOX_REGIONS_DEMOS:
        return None
    from provisa.api.sandbox_tier import template_org_id

    org = template_org_id(demo)
    held = _child_routes.get(org)
    if held is not None and held[1] > time.monotonic():
        return None
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(UPSTREAM_CONNECT_TIMEOUT_S),
        verify=not SANDBOX_SUPERVISOR_URL.startswith("https://"),
    ) as client:
        answer = await client.get(f"{SANDBOX_SUPERVISOR_URL}/children/{org}")
    body = answer.json()
    if answer.status_code == 404 and body.get("code") == "sandbox.no_process":
        return None
    if answer.status_code != 200:
        raise SandboxProcessRefused(answer.status_code, body)
    if body["ready"]:
        return None
    if body["queued"] is not None:
        return JSONResponse(
            {
                "detail": f"The {demo} demo is waiting for a demo server to start it",
                "code": "sandbox.demo_queued",
                "params": {"demo": demo, **body["queued"]},
            },
            status_code=503,
        )
    return JSONResponse(
        {
            "detail": f"The {demo} demo is still being prepared; try again shortly",
            "code": "sandbox.demo_not_ready",
            "params": {"demo": demo},
        },
        status_code=503,
    )


def forget_child(base: str) -> None:
    """A process at ``base`` refused a connection: ask the supervisor again next time."""
    for org, (held, _expires) in list(_child_routes.items()):
        if held == base:
            del _child_routes[org]


async def resolve_api_base(method: str, full_path: str, headers: Mapping[str, str]) -> str:
    """:func:`api_base_for`, with each sandbox-tier org reached at its own process when the
    sandbox machine runs a supervisor (REQ-2006, amended 2026-11-30)."""
    if full_path.startswith(SANDBOX_ADDRESS_PREFIX):
        return API_BASE_URL
    if SANDBOX_SUPERVISOR_URL is None:
        return api_base_for(full_path, headers)
    from provisa.core.org_ids import is_template_org
    from provisa.security.sni import org_from_host

    org = org_from_host(headers.get("host")) or headers.get("x-org-provisa")
    node = _regions_node(full_path, org)
    if node is not None:
        return node
    target = _sandbox_org_of(full_path, org)
    if target is None:
        return API_BASE_URL
    # The one POST a demo's template's process is sent through here is an open.
    return await child_base_for(target, opening=method == "POST" and is_template_org(target))


def _is_sandbox_base(base: str) -> bool:
    """Whether ``base`` is on the sandbox machine: the tier, a regions node, or one of the
    supervisor's processes."""
    if base == SANDBOX_API_URL or base in SANDBOX_REGIONS_NODES.values():
        return True
    if SANDBOX_SUPERVISOR_URL is None:
        return False
    return httpx.URL(base).host == httpx.URL(SANDBOX_SUPERVISOR_URL).host


def api_base_for(full_path: str, headers: Mapping[str, str]) -> str:
    """The API process that serves this request: the sandbox tier for a sandbox-tier org (named by
    the Host subdomain, or by ``x-org-provisa`` on the control-plane host, as the API binds it --
    REQ-1276) and for opening a demo; the deployment's API for everything else."""
    if SANDBOX_API_URL is None or full_path.startswith(SANDBOX_ADDRESS_PREFIX):
        return API_BASE_URL
    from provisa.api.sandbox_tier import is_sandbox_tier_org
    from provisa.security.sni import org_from_host

    org = org_from_host(headers.get("host")) or headers.get("x-org-provisa")
    node = _regions_node(full_path, org)
    if node is not None:
        return node
    if full_path.startswith(DEMO_OPEN_PREFIXES) or (org is not None and is_sandbox_tier_org(org)):
        return SANDBOX_API_URL
    return API_BASE_URL


def _regions_node(full_path: str, org: str | None) -> str | None:
    """The regions-tier node that serves this request, or None when the regions tier does not: one
    of its sandboxes, by the region its id names, or opening one of its demos
    (``public/demos/<name>``, ``sandboxes/<name>``), by the demo's node. A demo
    PROVISA_SANDBOX_REGIONS_DEMOS does not name is not the regions tier's. A region no node serves
    is refused (:class:`RegionUnrouted`)."""
    from provisa.core.org_ids import regions_sandbox_region

    region = None if org is None else regions_sandbox_region(org)
    what = f"sandbox {org}"
    if region is None:
        for prefix in DEMO_OPEN_PREFIXES:
            if full_path.startswith(prefix):
                demo = full_path[len(prefix) :].split("/", 1)[0]
                if demo in SANDBOX_REGIONS_DEMOS:
                    region, what = SANDBOX_REGIONS_DEMOS[demo], f"demo {demo}"
                break
    if region is None:
        return None
    if region not in SANDBOX_REGIONS_NODES:
        raise RegionUnrouted(region, what)
    return SANDBOX_REGIONS_NODES[region]


# Upstream read budget for the proxy leg. A request that outlives it is reported as a 504
# naming the method, path and elapsed seconds, so the offending endpoint is identifiable
# from the log alone — the bare httpx.ReadTimeout traceback carries no request path.
#
# It must exceed the engine wake it may be waiting on. The first query after a shard has idled to
# zero blocks in ensure_engine_awake for as long as Autopilot takes to provision a node and pull the
# images — PROVISA_ENGINE_READY_TIMEOUT, 420s (REQ-1448, REQ-1464). A shorter budget here does not
# shorten that wait, it only kills the request that is paying for it, so the user sees a 504 on
# every first query and the wake they triggered completes with nobody left to serve.
#
# REQ-1913: it is the operator setting `ui.proxy_timeout`. This process has no control plane, so
# it asks the API for the setting and holds the answer for SETTINGS_TTL_SECONDS — the same few
# seconds a worker holds its settings snapshot. The resolution order is the one every setting has:
# the value stored through the settings page, else this process's PROVISA_UI_PROXY_TIMEOUT, else
# what the API resolved (its declared default).
_PROXY_TIMEOUT_ENV = "PROVISA_UI_PROXY_TIMEOUT"
_UI_SETTINGS_PATH = "/internal/ui-server-settings"
SETTINGS_TTL_SECONDS = 5.0
# How long the UI server waits for the API to answer the settings question itself.
_SETTINGS_ASK_TIMEOUT_S = 10.0
#: How long the proxy waits for an upstream to accept the connection (see handler).
UPSTREAM_CONNECT_TIMEOUT_S = 5.0
# (when it was read, the proxy timeout in seconds).
_settings_held: tuple[float, float] | None = None


async def _ask_api_for_settings() -> dict:
    async with httpx.AsyncClient(timeout=_SETTINGS_ASK_TIMEOUT_S, verify=_API_VERIFY) as client:
        resp = await client.get(f"{API_BASE_URL}{_UI_SETTINGS_PATH}")
        resp.raise_for_status()
        return resp.json()


def _resolved_proxy_timeout(answer: dict) -> float:
    if answer["source"] == "stored":
        return float(answer["value"])
    own = os.environ.get(_PROXY_TIMEOUT_ENV)
    if own:
        try:
            return float(own)
        except ValueError:
            raise ValueError(f"{_PROXY_TIMEOUT_ENV} is {own!r}: not a number of seconds") from None
    return float(answer["value"])


async def proxy_timeout_s() -> float:
    """The upstream read budget in force. Raises what the API call raised when nothing is held
    yet: with no answer there is no value, and the request being proxied cannot reach the API
    either. A refresh the API does not answer leaves the value already held in force."""
    global _settings_held
    held = _settings_held
    if held is not None and time.monotonic() - held[0] < SETTINGS_TTL_SECONDS:
        return held[1]
    try:
        answer = await _ask_api_for_settings()
    except httpx.HTTPError:
        if held is None:
            raise
        _log.warning("settings refresh not answered by the API; proxy timeout stays %.0fs", held[1])
        return held[1]
    value = _resolved_proxy_timeout(answer["proxy_timeout"])
    _settings_held = (time.monotonic(), value)
    return value


_log = logging.getLogger("provisa.ui_server")

# Paths that are always served from static files (never proxied).
# /docs-site/ holds the bundled MkDocs Material site (served same-origin so the
# in-app Docs reader works airgapped when the hosted site is unreachable). The
# SPA route /docs is NOT here — it renders the reader, which iframes /docs-site/.
_STATIC_PREFIXES = (
    "/assets/",
    "/monacoeditorwork/",
    "/docs-site/",
    "/favicon",
    "/icon.svg",
    "/icon-192.png",
    "/icon-512.png",
    "/apple-touch-icon.png",
    "/site.webmanifest",
    # REQ-1348: the cross-subdomain auth relay. It loads as an iframe subresource, not a
    # navigation, so without this it would be treated as an API call and proxied upstream
    # instead of being served as the built page.
    "/auth-relay.html",
    # The Schema Explorer's SDL view renders GraphQL Voyager inside a srcDoc iframe, which pulls
    # these vendored bundles as script/style subresources — not navigations. Without the prefix
    # they fall through to the API proxy and come back 401, and the iframe renders blank.
    "/voyager/",
    # The REST docs page (provisa/api/rest/openapi_spec.py) is a srcDoc iframe that loads Swagger UI
    # as script/style subresources. The UI build copies them from the swagger-ui-dist npm package,
    # so a pip-installed Provisa never reaches a CDN for them (docs/arch/fetch-sources.md).
    "/swagger-ui/",
)

#: REQ-1923: the page an issuer sends the operator's browser back to after a source sign-in. Its
#: address carries the issuer's one-time code in its query, so the page is served with no
#: referrer to leak it by, is never cached, and its query never reaches the access log.
SOURCE_SIGN_IN_PATH = "/source-sign-in.html"
_SOURCE_SIGN_IN_HEADERS = {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


class _NoSignInQuery(logging.Filter):
    """Drops the query from the access log's line for :data:`SOURCE_SIGN_IN_PATH`.

    uvicorn's access record carries (client, method, path with query, HTTP version, status)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path, has_query, _ = args[2].partition("?")
            if has_query and path == SOURCE_SIGN_IN_PATH:
                record.args = (*args[:2], path, *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_NoSignInQuery())

# Disable this proxy app's own Swagger so /docs falls through to the SPA (the API's
# Swagger lives at /data/openapi/docs, reachable through the proxy).
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _ui_address() -> str | None:
    """The address the UI is served at (``mail.base_url``), for a query node's refusal. Read only
    on a query node, which is launched by ``provisa run`` and so holds the loaded config; a
    standalone UI process (``uvicorn provisa.ui_server:app``) loads no config and never reads it."""
    from provisa.api.app import state

    return state.config.mail.base_url if state.config is not None else None


# REQ-1916 (amended 2026-11-02): only a coordinator or an every-mode node serves the UI; this whole
# server is UI, so on a query node every path is refused, naming where the UI is.
app.add_middleware(QueryUiGate, refuses=lambda _path: True, ui_address=_ui_address)

assets_dir = STATIC_DIR / "assets"
if assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

monaco_dir = STATIC_DIR / "monacoeditorwork"
if monaco_dir.is_dir():
    app.mount("/monacoeditorwork", StaticFiles(directory=monaco_dir), name="monacoeditorwork")


# REQ-2071: the Data Science area's in-browser Python (Pyodide, its packages, the provisa-client
# wheel) comes from the provisa-notebook package, a dependency of every install. An install that
# lacks its assets is broken: it is logged with the remedy, no /pyodide is served, and the Data
# Science area says the server's notebook assets are missing. Nothing else stops working.
def _mount_pyodide() -> None:
    if importlib.util.find_spec("provisa_notebook") is None:
        _log.error("provisa-notebook is not installed: reinstall provisa (REQ-2071)")
        return
    from provisa_notebook import lite_dir, pyodide_dir

    try:
        pyodide, lite = pyodide_dir(), lite_dir()
    except FileNotFoundError as exc:
        _log.error("the notebook assets are missing: %s (REQ-2071)", exc)
        return
    app.mount("/pyodide", StaticFiles(directory=pyodide), name="pyodide")
    # The JupyterLite site; html=True answers its directory URLs with their index.html.
    app.mount("/lite", StaticFiles(directory=lite, html=True), name="lite")


_mount_pyodide()


def is_spa_navigation(method: str, headers: Mapping[str, str]) -> bool:  # REQ-1006
    # Sec-Fetch-Dest: document identifies a real page load / deep-link refresh.
    # All browsers Provisa ships against emit it; when absent (legacy UA) fall
    # back to the Accept: text/html + GET pair, which carries the same meaning.
    # Anything else (fetch/XHR/EventSource: empty; iframe subresource; any
    # non-GET) is an API request and is proxied — never served index.html.
    dest = headers.get("sec-fetch-dest")
    return dest == "document" or (
        dest is None and method == "GET" and "text/html" in headers.get("accept", "")
    )


@app.get("/firebase-config.js")
async def firebase_config() -> Response:  # REQ-1266
    # The SPA's Firebase web config (public client keys — apiKey/authDomain/projectId)
    # is injected at runtime from the node's environment, so a single built image
    # serves any Firebase project: the deploy (terraform -> first-launch) sets the
    # VITE_FIREBASE_* env on this UI container. index.html loads this before the app
    # bundle, exposing window.__PROVISA_FIREBASE__ for lib/firebase.ts.
    #
    # When the deployment is not Firebase-backed (basic/none), the vars are absent and
    # this emits null — the login page never imports lib/firebase in that case, so null
    # is the configured-off state, not a hidden error. All three must be present
    # together; a partial set is a misconfiguration and yields null rather than a
    # broken initializeApp.
    api_key = os.environ.get("VITE_FIREBASE_API_KEY", "")
    auth_domain = os.environ.get("VITE_FIREBASE_AUTH_DOMAIN", "")
    project_id = os.environ.get("VITE_FIREBASE_PROJECT_ID", "")
    if api_key and auth_domain and project_id:
        cfg_dict = {"apiKey": api_key, "authDomain": auth_domain, "projectId": project_id}
        # Optional Microsoft (Azure AD/Entra) tenant restriction; injected at runtime so the
        # prebuilt image need not bake it. Absent => firebase.ts uses "common".
        azure_tenant = os.environ.get("VITE_AZURE_TENANT", "")
        if azure_tenant:
            cfg_dict["azureTenant"] = azure_tenant
        cfg = json.dumps(cfg_dict)
        body = f"window.__PROVISA_FIREBASE__ = {cfg};"
    else:
        body = "window.__PROVISA_FIREBASE__ = null;"
    return Response(
        content=body,
        media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/deployment-config.js")
async def deployment_config() -> Response:  # REQ-1276, REQ-1348
    # The base domain this deployment addresses orgs under (cloud.provisa.dev declares
    # provisa.dev), injected at runtime like the Firebase config above so one built image serves
    # any deployment. index.html loads this before the app bundle, exposing
    # window.__PROVISA_ORG_BASE_DOMAIN__ for lib/authHost.ts. Unset — a Codespace, localhost, a
    # custom single host — emits null: the UI then reads no org from its host and runs as the
    # deployment's one address, instead of guessing a zone from the host's shape.
    base = os.environ.get("VITE_ORG_BASE_DOMAIN", "").strip()
    return Response(
        content=f"window.__PROVISA_ORG_BASE_DOMAIN__ = {json.dumps(base or None)};",
        media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


@app.api_route(
    "/{full_path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    response_model=None,
)
async def handler(request: Request, full_path: str) -> Response:  # REQ-057, REQ-058, REQ-559
    # ── A source sign-in's return page (REQ-1923) ────────────────────────────
    if request.url.path == SOURCE_SIGN_IN_PATH:
        page = STATIC_DIR / SOURCE_SIGN_IN_PATH.lstrip("/")
        if not page.is_file():
            return HTMLResponse(
                "<h1>Provisa UI not bundled</h1>", status_code=503, headers=_SOURCE_SIGN_IN_HEADERS
            )
        return FileResponse(page, headers=_SOURCE_SIGN_IN_HEADERS)

    # ── Static asset — serve from disk ───────────────────────────────────────
    if any(request.url.path.startswith(p) for p in _STATIC_PREFIXES):
        if request.url.path.startswith("/docs-site/"):
            # REQ-2114: use the mode-specific directory (provisa.docs_site_path). In the dev tree,
            # Vite serves provisa-ui/public/docs-site; in the image, static/docs-site; in the
            # wheel, provisa/_ui/docs-site. STATIC_DIR is static/ in the dev tree, which holds a
            # stale gitignored copy that must not be served instead.
            rel = full_path[len("docs-site/") :]
            candidate = DOCS_SITE / rel
        else:
            candidate = STATIC_DIR / full_path
        if candidate.is_file():
            return FileResponse(candidate)
        # MkDocs uses directory URLs (/docs-site/security/ -> .../security/index.html);
        # serve the directory index so the offline site navigates correctly.
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return FileResponse(candidate / "index.html")

    # ── SPA root — serve index.html ───────────────────────────────────────────
    index = STATIC_DIR / "index.html"
    if not index.is_file():
        return HTMLResponse(
            "<h1>Provisa UI not bundled</h1><p>Static files were not built into this image.</p>",
            status_code=503,
        )

    # ── SPA shell — only for genuine top-level navigations ───────────────────
    # Sec-Fetch-Dest: document identifies a real page load / deep-link refresh.
    # All browsers Provisa ships against emit it; when absent (legacy UA) fall
    # back to the Accept: text/html + GET pair, which carries the same meaning.
    # Anything else (fetch/XHR/EventSource: empty; iframe subresource; any
    # non-GET) is an API request and is proxied below — never served index.html.
    if is_spa_navigation(request.method, request.headers):
        # no-store: an SPA route and an API route can share a path (/admin/ai-models is both a
        # tab and its own GET endpoint). FileResponse alone sends last-modified/etag with no
        # Cache-Control, so the browser heuristically caches the shell under that URL and then
        # answers the tab's fetch() from cache — the API is never reached and the JSON parse
        # dies on "<!doctype". The shell is per-navigation content; it is never cacheable.
        return FileResponse(index, headers={"Cache-Control": "no-store"})

    # ── API proxy — forward to the provisa API, surfacing its real status ─────
    try:
        waiting = await status_while_starting(request.method, full_path)
        if waiting is not None:
            return waiting
        base = await resolve_api_base(request.method, full_path, request.headers)
    except SandboxProcessRefused as exc:  # REQ-2006
        _log.error("%s: %s %s", exc, request.method, full_path)
        return JSONResponse(exc.body, status_code=exc.status)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        # The supervisor refused or did not answer: the sandbox VM is off, suspended or starting.
        assert SANDBOX_SUPERVISOR_URL is not None
        if sandbox_wake.SANDBOX_INSTANCE is not None:
            return await _sandbox_starting(sandbox_wake.SANDBOX_INSTANCE, SANDBOX_SUPERVISOR_URL)
        return HTMLResponse("API unavailable", status_code=502)
    except RegionUnrouted as exc:  # REQ-2068
        _log.error("%s: %s %s", exc, request.method, full_path)
        return JSONResponse(
            {
                "detail": str(exc),
                "code": "sandbox.region_unrouted",
                "params": {"region": exc.region},
            },
            status_code=502,
        )
    target = f"{base}/{full_path}"
    if request.url.query:
        target = f"{target}?{request.url.query}"

    body = await request.body()
    headers = {
        k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")
    }

    try:
        proxy_timeout = await proxy_timeout_s()
    except httpx.HTTPError:
        return HTMLResponse("API unavailable", status_code=502)
    started = time.monotonic()
    # The same internal-hop rule as _API_VERIFY, for whichever API process this request reaches.
    verify = not base.startswith("https://")
    # The upstream response is read as it arrives: a subscription's event stream never ends on
    # its own, so a proxy that waited for the whole body sent the browser none of its frames.
    # The connect is bounded apart from the read: every upstream is on this host or this VPC,
    # where a listening server accepts in milliseconds. A powered-off sandbox VM answers nothing
    # at all, and with the read budget as the connect budget the kernel's SYN retries held the
    # demo's open for 139 s before the VM was even started (cloud, 2026-11-28).
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(proxy_timeout, connect=UPSTREAM_CONNECT_TIMEOUT_S), verify=verify
    )
    handed_on = False  # the client now belongs to the streamed response, which closes it
    try:
        try:
            upstream = await client.send(
                client.build_request(
                    method=request.method,
                    url=target,
                    headers=headers,
                    content=body,
                ),
                stream=True,
            )
            sandbox_wake.answered(base)
            if not upstream.headers.get("content-type", "").startswith("text/event-stream"):
                await upstream.aread()
        except (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.RemoteProtocolError,
            httpx.ReadError,
        ) as exc:
            # Refused, unanswered (a powered-off VM), or accepted and dropped unanswered: a deploy
            # recreating the API's container drops the requests under way there, and left
            # unhandled that escaped as a bare ASGI 500. Both sandbox tiers run on the sandbox VM
            # (REQ-2068).
            if not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                _log.error(
                    "upstream dropped the request (%s): %s %s",
                    type(exc).__name__,
                    request.method,
                    target,
                )
            sandbox = _is_sandbox_base(base)
            forget_child(base)
            if sandbox and sandbox_wake.SANDBOX_INSTANCE is not None:
                return await _sandbox_starting(sandbox_wake.SANDBOX_INSTANCE, base)
            return HTMLResponse("API unavailable", status_code=502)
        except httpx.TimeoutException as exc:
            # The upstream accepted the connection but did not finish in the budget. Left
            # unhandled this escapes as an ASGI 500 whose traceback names only httpx frames,
            # so the slow endpoint is unidentifiable. Log the request line and hand the
            # browser a 504 that names it too.
            elapsed = time.monotonic() - started
            _log.error(
                "proxy timeout after %.1fs (%s): %s %s",
                elapsed,
                type(exc).__name__,
                request.method,
                target,
            )
            return Response(
                content=(
                    f"Upstream API did not respond within {elapsed:.0f}s "
                    f"({type(exc).__name__}): {request.method} /{full_path}"
                ),
                status_code=504,
                media_type="text/plain",
            )

        # The API is reachable to the browser only through this proxy's own origin.
        # FastAPI's trailing-slash and other redirects emit an absolute Location on the
        # internal host (http://provisa:8000/...), which the browser cannot resolve —
        # the fetch dies as "Failed to fetch". Rewrite it back to a path on our origin.
        resp_headers = dict(upstream.headers)
        location = resp_headers.get("location")
        if location and location.startswith(API_BASE_URL):
            resp_headers["location"] = location[len(API_BASE_URL) :] or "/"

        if not upstream.is_stream_consumed:
            # An event stream: each frame is passed on as it arrives, and the upstream and its
            # client are closed when it ends or the browser goes away.
            streamed = StreamingResponse(
                _frames(upstream, target),
                status_code=upstream.status_code,
                headers=resp_headers,
                background=BackgroundTask(_close_upstream, upstream, client),
            )
            handed_on = True
            return streamed
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=resp_headers,
        )
    finally:
        if not handed_on:
            await client.aclose()


async def _frames(upstream: httpx.Response, target: str) -> AsyncIterator[bytes]:
    """An upstream event stream's bytes as they arrive. The API ends a stream at its request
    timeout (REQ-1905) by dropping the connection; the browser's stream then ends there too."""
    try:
        async for chunk in upstream.aiter_raw():
            yield chunk
    except httpx.HTTPError as exc:
        _log.warning("event stream from %s ended: %s", target, exc)


async def _close_upstream(upstream: httpx.Response, client: httpx.AsyncClient) -> None:
    await upstream.aclose()
    await client.aclose()
