# Copyright (c) 2026 Kenneth Stott
# Canary: ba111767-8713-4077-ab57-c3c0bc989fa8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Front-door proxy for the SaaS coordinator (REQ: wake-on-hit + idle-suspend, REQ-2006).

Runs on the always-free e2-micro that owns the shared static IP. Splices every
protocol port straight through to the coordinator when it is up. When it is
down, a hit wakes nothing: HTTPS ports get a TLS "waking up" page (browser) /
503 JSON (API), and only that page's own script wakes it -- a same-origin POST
to WAKE_PATH -- so a client that does not run the page (a scanner) wakes
nothing (2026-12-21: scanners woke it 69 times in a day and spent the cost
guard's daily hours). Woken, a suspended coordinator is resumed, a stopped one
(a deploy's or an operator's stop) started. Raw TCP ports never wake it: while
it is waking or being updated they are held open until it accepts, then
spliced; asleep, they are refused, a pgwire client with a message saying how
to wake it. After idle_stop_minutes with zero
traffic the coordinator is suspended again: suspended, it keeps its memory, so
its servers, its control-plane database and the API's built state resume as
they were instead of booting again.

stdlib only (python3.10 / ubuntu 22.04); thread-per-connection is deliberate —
this box fronts dev-scale traffic, not the data plane.
"""

import datetime
import ipaddress
import json
import logging
import select
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("front-door")

CONFIG_PATH = "/etc/provisa-front-door/config.json"
#: The cost guard's limits and the hours it has counted (cost_guard.py, on this same machine).
GUARD_CONFIG_PATH = Path("/etc/provisa-front-door/cost-guard.json")
GUARD_STATE_PATH = Path("/var/lib/provisa-cost-guard/state.json")
with open(CONFIG_PATH, encoding="utf-8") as fh:
    CFG = json.load(fh)

PROJECT = CFG["project"]
ZONE = CFG["zone"]
INSTANCE = CFG["instance"]
SANDBOX_INSTANCE = CFG["sandbox_instance"]  # "" where the sandbox tier has no VM of its own
BACKEND_HOST = CFG["backend_host"]
PORTS = {int(p): meta for p, meta in CFG["ports"].items()}
STATUS_PORT = CFG["status_port"]
STATUS_TOKEN = CFG["status_token"]
IDLE_STOP_SECONDS = CFG["idle_stop_minutes"] * 60
BOOT_GRACE_SECONDS = CFG["boot_grace_seconds"]
# Whose traffic wakes the coordinator and counts as use of it: the same CIDRs the firewall's
# protocols rule admits (terraform var.public_cidrs), so a client that is not allowed to reach the
# coordinator can neither wake it nor keep it awake. cloud.provisa.dev is public (0.0.0.0/0): any
# visitor whose browser runs the waking page wakes it and waits (WAKE_PATH), START_DEBOUNCE_SECONDS
# bounds the start calls, and the cost guard's daily hours (cost_guard.py) bound the bill.
ACTIVITY_NETWORKS = [ipaddress.ip_network(c) for c in CFG["activity_cidrs"]]
TLS_CERT = CFG["tls_cert"]  # path; "" when the deploy runs without TLS material
TLS_KEY = CFG["tls_key"]

BACKEND_CONNECT_TIMEOUT = 2.0
HEALTH_PATH = "/health"
HEALTH_TIMEOUT = 2.5
HEALTH_CACHE_TTL = 3.0
WAKE_HOLD_SECONDS = 110  # raw-TCP clients: hold until boot completes or they give up
STATUS_CACHE_TTL = 10.0
START_DEBOUNCE_SECONDS = 30.0
#: What a wake from idle takes, for the page's progress. The wait WAKING_TEXT and waking_json state
#: is this; measure it again when it moves.
WAKE_SECONDS = 300
#: The paths a demo is opened by, as ui_server.DEMO_OPEN_PREFIXES and the live demos' page: a
#: visitor here needs the sandbox VM too.
DEMO_PATHS = ("/demos", "/public/demos/", "/sandboxes/")
#: Where the waking page's script asks for the wake: a POST from the page's own origin, with the
#: page's path in ``for`` (a demo's page wakes the sandbox VM too). Nothing else wakes the
#: coordinator through a protocol port; the status port's authenticated POST /wake is the deploys'.
WAKE_PATH = "/__front-door/wake"
#: Instance states in which the coordinator is going or gone down: a request finding it so is
#: answered that it is waking (the page will wake it), and a raw protocol client is refused.
ASLEEP_STATUSES = ("SUSPENDING", "SUSPENDED", "STOPPING", "STOPPED", "TERMINATED")
#: How long a raw client that is refused gets to send its opening bytes (_refuse_raw).
REFUSE_READ_SECONDS = 5.0
#: pgwire's opening codes (the PostgreSQL frontend/backend protocol).
PG_SSL_REQUEST = 80877103
PG_GSSENC_REQUEST = 80877104
PG_PROTOCOL_3 = 196608
ASLEEP_PGWIRE_MESSAGE = (
    "Provisa is asleep, and a protocol connection does not wake it. Open the web UI in a browser "
    "to wake it (about five minutes), then connect again."
)
#: Hours that must be left of the day's limit for a visitor to wake the coordinator: with less, the
#: cost guard would suspend it again while it was still coming up or just after.
WAKE_MIN_HOURS = 0.5
#: An address is a visitor, whose traffic keeps the coordinator awake, once its browser has run the
#: waking page or it has exchanged this much in VISITOR_WINDOW_SECONDS. A scanner's probe is a few
#: hundred bytes: on 2026-12-25, 148 addresses probed the ports, and any one of them kept it awake.
VISITOR_BYTES = 64 * 1024
VISITOR_WINDOW_SECONDS = 3600.0
#: How long a suspend may take before the coordinator is stopped instead (a good one took 1 to 3 minutes).
SUSPEND_WAIT_SECONDS = 300.0
SUSPEND_POLL_SECONDS = 10.0
SPLICE_BUF = 65536
#: How long a spliced connection may carry no byte either way before the proxy drops it. It must
#: outlast the slowest request the app answers in one go: the UI server's own proxy timeout
#: (ui.proxy_timeout, REQ-1448: 480 s, the engine wake a first query may wait on) and a demo
#: sandbox's open. At 300 s it cut those first, and the visitor saw "Server disconnected".
SPLICE_IDLE_SECONDS = 600
DRAIN_TIMEOUT = 0.5  # bound on reading the rest of a request before closing; see _drain
DRAIN_LIMIT = 1 << 20

_state_lock = threading.Lock()
_last_activity = time.monotonic()
_active_conns = 0
_last_start_call = 0.0
_last_sandbox_call = float("-inf")
# When this proxy last STARTED a stopped coordinator (monotonic), as opposed to merely being asked
# to. A backend that is not answering inside the boot grace after it is being woken from idle; one
# that is not answering otherwise was started or restarted by someone else -- a deploy, an upgrade's
# first launch, an operator's reset -- and the page says it is being updated.
_last_woke = float("-inf")
_status_cache = ("", 0.0)
_health_cache: dict[int, tuple[bool, float]] = {}
#: What each port's last /health probe got, and how long it took: the reason a 503 is logged with.
_health_why: dict[int, tuple[str, float]] = {}

#: Per address: when its window began, the bytes it has exchanged since, whether its browser ran the page.
_peers: dict[str, tuple[float, int, bool]] = {}

_metadata_token = ("", 0.0)


def _gcp_token() -> str:
    global _metadata_token
    tok, exp = _metadata_token
    if time.time() < exp - 60:
        return tok
    req = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        payload = json.loads(resp.read())
    _metadata_token = (payload["access_token"], time.time() + payload["expires_in"])
    return _metadata_token[0]


def _compute_api(method: str, path: str) -> dict:
    url = f"https://compute.googleapis.com/compute/v1/projects/{PROJECT}/zones/{ZONE}/{path}"
    req = urllib.request.Request(url, method=method)
    req.add_header("Authorization", f"Bearer {_gcp_token()}")
    if method == "POST":
        req.add_header("Content-Length", "0")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def coordinator_status(fresh: bool = False) -> str:
    global _status_cache
    status, at = _status_cache
    if not fresh and status and time.monotonic() - at < STATUS_CACHE_TTL:
        return status
    status = _compute_api("GET", f"instances/{INSTANCE}")["status"]
    _status_cache = (status, time.monotonic())
    return status


def coordinator_uptime_seconds() -> float:
    """Seconds since the coordinator last came up -- started or resumed -- from the instance itself.

    The boot grace has to cover every start, not only the ones this proxy issued: an operator
    running `gcloud compute instances start` or `reset` for a deploy leaves _last_start_call
    untouched and _last_activity at its pre-stop value, so the reaper stopped the box on its
    next tick — mid startup script. lastStartTimestamp is the instance's own record of when it
    came up, so a start from any source counts. A resume leaves lastStartTimestamp at the boot
    before the suspend and records lastResumeTimestamp instead: the later of the two is when it
    came up.
    """
    instance = _compute_api("GET", f"instances/{INSTANCE}")
    up = [instance["lastStartTimestamp"]]
    # The Compute API sets lastResumeTimestamp only on an instance that has been resumed; one
    # never suspended has none, and came up at its start (REQ-2006).
    if "lastResumeTimestamp" in instance:
        up.append(instance["lastResumeTimestamp"])
    came_up = max(datetime.datetime.fromisoformat(t) for t in up)
    delta = datetime.datetime.now(datetime.timezone.utc) - came_up
    return delta.total_seconds()


def wake_verb(status: str) -> str | None:
    """The Compute API call that brings back an instance in ``status``: a stopped one is started, a
    suspended one resumed (a start is refused for it), one up or coming up is left alone (None)."""
    if status in ("TERMINATED", "STOPPED"):
        return "start"
    if status == "SUSPENDED":
        return "resume"
    return None


def trigger_wake() -> None:
    global _last_start_call, _last_woke
    with _state_lock:
        if time.monotonic() - _last_start_call < START_DEBOUNCE_SECONDS:
            return
        _last_start_call = time.monotonic()
    try:
        status = coordinator_status(fresh=True)
        verb = wake_verb(status)
        if verb is not None:
            log.info("waking %s (status=%s)", INSTANCE, status)
            _compute_api("POST", f"instances/{INSTANCE}/{verb}")
            _last_woke = time.monotonic()
        else:
            log.info("wake requested but %s is %s; not starting", INSTANCE, status)
    except urllib.error.URLError as exc:
        log.error("wake failed: %s", exc)


def start_sandbox() -> None:
    """Start the sandbox VM if it is down (resume it if suspended). Failures are the log's: the UI server starts it too, as
    the first request for the tier finds it down (provisa/sandbox_wake.py)."""
    try:
        status = _compute_api("GET", f"instances/{SANDBOX_INSTANCE}")["status"]
        # The sandbox VM suspends itself when idle (provisa.scheduler.jobs.stop_idle_sandbox_vm).
        verb = wake_verb(status)
        if verb is not None:
            log.info("waking %s (status=%s)", SANDBOX_INSTANCE, status)
            _compute_api("POST", f"instances/{SANDBOX_INSTANCE}/{verb}")
    except urllib.error.URLError as exc:
        log.error("sandbox wake failed: %s", exc)


def wake_sandbox(wait: bool = False) -> None:
    """A request for a demo reached a coordinator that is not up: the sandbox VM is started beside
    it, not after it, so the visitor waits for the two once. Never for other traffic: a wake of the
    coordinator alone needs no second VM. ``wait``: on this thread, not one of its own."""
    global _last_sandbox_call
    if not SANDBOX_INSTANCE:
        return
    with _state_lock:
        if time.monotonic() - _last_sandbox_call < START_DEBOUNCE_SECONDS:
            return
        _last_sandbox_call = time.monotonic()
    if wait:
        start_sandbox()
    else:
        threading.Thread(target=start_sandbox, daemon=True).start()


def waking_from_idle() -> bool:
    """Whether the coordinator is down because this proxy is waking it from idle (see _last_woke)."""
    return time.monotonic() - _last_woke < BOOT_GRACE_SECONDS


def asleep() -> bool:
    """Whether the coordinator is going or gone down and nothing here is waking it."""
    return not waking_from_idle() and coordinator_status() in ASLEEP_STATUSES


def wake_text_applies() -> bool:
    """Whether a request that found the coordinator down is told it is waking, as opposed to being
    updated: this proxy woke it, or it is asleep and the page's script is about to wake it."""
    return waking_from_idle() or coordinator_status() in ASLEEP_STATUSES


def _touch() -> None:
    global _last_activity
    _last_activity = time.monotonic()


def note_traffic(peer: str, size: int, ran_page: bool = False) -> bool:
    """Count ``size`` bytes for this address and say whether it is a visitor (VISITOR_BYTES)."""
    now = time.monotonic()
    with _state_lock:
        for old in [a for a, (at, _, _) in _peers.items() if now - at > VISITOR_WINDOW_SECONDS]:
            del _peers[old]
        # An address not seen in this window starts one.
        at, seen, page = _peers.get(peer, (now, 0, False))
        page = page or ran_page
        _peers[peer] = (at, seen + size, page)
    return page or seen + size >= VISITOR_BYTES


def opens_again_at(demo: bool = False) -> datetime.datetime | None:
    """When the coordinator, and for a demo's page the sandbox VM too, may next be woken; None: now.

    The cost guard suspends it past its daily hours, so a wake then was undone within minutes while
    the page still promised it in five (2026-12-25). Its own limits and counted hours are read here.
    """
    limits = json.loads(GUARD_CONFIG_PATH.read_text())["daily_max_hours"]
    # The guard writes the state at its first run: before it, no hours have been counted.
    if not GUARD_STATE_PATH.exists():
        return None
    state = json.loads(GUARD_STATE_PATH.read_text())
    needed = [INSTANCE, SANDBOX_INSTANCE] if demo and SANDBOX_INSTANCE else [INSTANCE]
    now = time.time()
    for minutes in range(0, 24 * 60 + 1, 5):
        at = now + minutes * 60
        # A machine the guard has not counted yet has no entry: it has run no hours.
        if all(
            sum(max(0.0, end - max(start, at - 24 * 3600)) for start, end in state.get(name, []))
            <= (limits[name] - WAKE_MIN_HOURS) * 3600
            for name in needed
        ):
            break
    if minutes == 0:
        return None
    return datetime.datetime.fromtimestamp(at, datetime.timezone.utc)


def counts_as_activity(peer: str) -> bool:
    """Whether a connection from this address is evidence the coordinator is in use."""
    addr = ipaddress.ip_address(peer)
    return any(addr in net for net in ACTIVITY_NETWORKS)


def _backend_connect(port: int, timeout: float = BACKEND_CONNECT_TIMEOUT):
    try:
        return socket.create_connection((BACKEND_HOST, port), timeout=timeout)
    except OSError:
        return None


def _backend_ready(port: int, fresh: bool = False) -> bool:
    """Whether the app behind an HTTPS port is SERVING, not merely accepting.

    A TCP accept is the UI container, which binds its port the moment it restarts. The API's
    lifespan runs long after that — it re-seeds the bootstrap org and rebuilds org_registry — and
    /health is the endpoint that only answers once it has finished. Splicing on the accept is what
    produced the middle state users saw: the waking page stopped appearing, the SPA loaded, and
    every call it made was refused, so the site said it could not reach Provisa. Held to /health,
    the client keeps getting the waking page until the whole path is up.

    The result is cached briefly because a browser opens several connections per page load and each
    one would otherwise cost a probe. ``fresh`` skips that read (never the write): a cached NO is
    an answer about a moment that has passed, and _https_ready re-asks it before calling a live
    site down.
    """
    ready, at = _health_cache.get(port, (False, 0.0))
    if not fresh and time.monotonic() - at < HEALTH_CACHE_TTL:
        return ready
    ready = False
    started = time.monotonic()
    try:
        sock = socket.create_connection((BACKEND_HOST, port), timeout=HEALTH_TIMEOUT)
    except TimeoutError:
        sock, why = None, "connect timed out"
    except OSError as exc:
        sock, why = None, f"connect failed: {exc}"
    if sock is not None:
        # The backend's certificate is issued for the public hostname and this dials the VM's
        # internal address, so a verifying context would fail on the name for a perfectly healthy
        # app. The hop is inside the VPC and the question here is liveness, not identity.
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            with ctx.wrap_socket(sock) as tls:
                tls.settimeout(HEALTH_TIMEOUT)
                tls.sendall(
                    f"GET {HEALTH_PATH} HTTP/1.1\r\nHost: {BACKEND_HOST}\r\n"
                    "Connection: close\r\n\r\n".encode()
                )
                status_line = tls.recv(SPLICE_BUF).split(b"\r\n", 1)[0].split()
                ready = len(status_line) > 1 and status_line[1] == b"200"
                why = f"answered {b' '.join(status_line[1:]).decode('latin-1') or 'nothing'}"
        except TimeoutError:
            why = f"no answer in {HEALTH_TIMEOUT}s"
        except (OSError, ssl.SSLError) as exc:
            why = f"failed: {exc}"
    _health_cache[port] = (ready, time.monotonic())
    _health_why[port] = (why, time.monotonic() - started)
    return ready


def _https_ready(port: int) -> bool:
    """The routing decision for an HTTPS port: is the site up, or does this connection wake it?

    _backend_ready is one connect, one request, one recv against a 2.5s budget, and a single
    unlucky sample — a GC pause in the app, a momentary accept backlog — answers NO for a site
    that is serving. That NO is then cached for HEALTH_CACHE_TTL, so every connection in the
    window gets the waking page and the SPA's XHRs fail against a live instance. This asks the
    instance state first (already cached, no network cost when it is warm) and re-probes past the
    cache only when the box is RUNNING: a genuinely stopped coordinator never pays a second
    connect timeout, and a live one is not declared down on one sample.
    """
    if _backend_ready(port):
        return True
    if coordinator_status() != "RUNNING":
        return False
    return _backend_ready(port, fresh=True)


def _splice(
    client: socket.socket, backend: socket.socket, activity: bool, peer: str | None = None
) -> None:
    """Pump bytes between the two sockets.

    ``activity`` says whether this connection may reset the idle clock -- see counts_as_activity.
    An unrecognised client is still served; it simply does not vote on the coordinator's lifetime.
    With ``peer``, neither does an address until it is a visitor (note_traffic).
    """

    def used(size: int) -> None:
        if activity and (peer is None or note_traffic(peer, size)):
            _touch()

    global _active_conns
    with _state_lock:
        _active_conns += 1
    used(0)
    try:
        # Both sockets stay BLOCKING. select() only decides what is readable; the
        # write is a blocking sendall, which is the only way it can deliver a body
        # larger than the peer's send buffer. On a non-blocking socket sendall
        # raises BlockingIOError the moment that buffer fills, which read as a dead
        # connection here and truncated every response at 2 x SPLICE_BUF (128 KiB) —
        # small assets fit and survived, the large vendor bundles did not.
        # Thread-per-connection is what makes the blocking write safe.
        client.setblocking(True)
        backend.setblocking(True)
        pairs = {client: backend, backend: client}
        while True:
            readable, _, errored = select.select(list(pairs), [], list(pairs), SPLICE_IDLE_SECONDS)
            if errored or not readable:
                return
            for sock in readable:
                try:
                    data = sock.recv(SPLICE_BUF)
                except OSError:
                    return
                if not data:
                    return
                used(len(data))
                try:
                    pairs[sock].sendall(data)
                except OSError:
                    return
    finally:
        with _state_lock:
            _active_conns -= 1
        used(0)
        for sock in (client, backend):
            try:
                sock.close()
            except OSError:
                pass


#: What the page says: woken from idle, or being updated (an upgrade, a deploy, a restart).
WAKING_TEXT = (
    "Waking your instance",
    "The environment scaled to zero while idle. It is starting now and will be ready in about five "
    "minutes. This page refreshes automatically.",
)
UPDATING_TEXT = (
    "Updating your instance",
    "The environment is being updated or restarted. It will be back shortly. This page refreshes "
    "automatically.",
)

#: The waking page's binary streams (REQ-1333): the one renderer the app's splash also runs
#: (provisa-ui/splash/binary-streams.js). Terraform writes it beside this file; in the repository
#: it is a symlink to the UI's copy.
BINARY_STREAMS_JS = (Path(__file__).resolve().parent / "binary-streams.js").read_text()

WAKE_HTML = """\
<!doctype html><html><head><title>Provisa &mdash; waking up</title>
<meta http-equiv="refresh" content="8">
<style>
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:radial-gradient(120% 120% at 50% 45%,#16213f 0%,#0f1117 55%,#0b0d13 100%);color:#e6edf3;overflow:hidden}
#wake-canvas{position:fixed;inset:0;width:100%;height:100%}
.wake-bar{margin:14px auto 6px;width:100%;height:4px;border-radius:2px;background:rgba(230,237,243,.15);overflow:hidden}
.wake-bar div{height:100%;background:#10B981}
.card{position:relative;text-align:center;max-width:26rem}
.mark{display:flex;flex-direction:column;align-items:center;gap:14px;animation:rise 700ms ease both}
.mark svg{filter:drop-shadow(0 0 22px rgba(16,185,129,.35))}
.word{font:600 15px/1 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;letter-spacing:.42em;text-indent:.42em;color:#e1e4ed;opacity:.9}
h2{margin:18px 0 8px;font-size:1.25rem}
p{margin:0;color:#9aa3b5;font-size:.9rem;line-height:1.5}
@keyframes rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:translateY(0)}}
@media (prefers-reduced-motion: reduce){.mark{animation:none}}
</style>
</head><body>
<canvas id="wake-canvas"></canvas>
<div class="card">
<div class="mark">
<svg viewBox="0 0 100 100" width="76" height="76" role="img" aria-label="Provisa">
<g fill="#e1e4ed"><rect x="28" y="18" width="15" height="64" rx="7"/><circle cx="50" cy="35" r="22"/></g>
<circle cx="50" cy="35" r="10.5" fill="#0f1117"/><circle cx="50" cy="35" r="4.5" fill="#10B981"/>
</svg>
<div class="word">PROVISA</div>
</div>
<h2>__HEADING__</h2>
<p>__MESSAGE__</p>
__PROGRESS__
</div>
<script>
__BINARY_STREAMS__
</script>
<script>
fetch("__WAKE_PATH__?for="+encodeURIComponent(location.pathname),{method:"POST",cache:"no-store"}).catch(function(){});
</script>
<script>
(function(){
var canvas=document.getElementById("wake-canvas");
if(!canvas||!canvas.getContext)return;
var mark=document.querySelector(".mark svg");
var card=document.querySelector(".card");
provisaBinaryStreams(canvas,{
center:function(){
var r=mark&&mark.getBoundingClientRect();
if(r&&r.width)return{x:r.left+r.width/2,y:r.top+r.height/2};
return{x:canvas.clientWidth/2,y:canvas.clientHeight*0.4};
},
avoid:function(){return card;},
reduce:window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches
});
})();
</script>
</body></html>""".replace("__BINARY_STREAMS__", BINARY_STREAMS_JS).replace(
    "__WAKE_PATH__", WAKE_PATH
)


def waking_page(text: tuple[str, str]) -> str:
    """The waking page: what is happening and, for a wake this proxy started, how far along it is.
    The page refreshes itself, so each answer shows the time gone. An update has no known length:
    it claims no progress."""
    heading, message = text
    progress = ""
    if text is WAKING_TEXT and _last_woke > float("-inf"):
        elapsed = int(time.monotonic() - _last_woke)
        # Held short of full: past the estimate, the page is still only waiting.
        percent = min(elapsed * 100 // WAKE_SECONDS, 95)
        progress = (
            f'<div class="wake-bar"><div style="width:{percent}%"></div></div>'
            f"<p>{elapsed // 60}:{elapsed % 60:02d} so far</p>"
        )
    return (
        WAKE_HTML.replace("__HEADING__", heading)
        .replace("__MESSAGE__", message)
        .replace("__PROGRESS__", progress)
    )


def out_of_hours_text(at: datetime.datetime) -> tuple[str, str]:
    return (
        "Out of running time for today",
        "This environment runs a limited number of hours a day, and today's are used up. "
        f"It opens again at about {at:%H:%M} UTC.",
    )


def out_of_hours_json(at: datetime.datetime) -> dict:
    """The answer to a fetch while the day's hours are used up, in waking_json's shape."""
    wait = max(60, int(at.timestamp() - time.time()))
    return {
        "detail": " ".join(out_of_hours_text(at)[1:]),
        "code": "front_door.coordinator_out_of_hours",
        "params": {"opens_at": at.isoformat(timespec="minutes"), "retry_after_seconds": wait},
        "retry_after_seconds": wait,
    }


def waking_json(waking: bool) -> dict:
    """The answer to a fetch. REQ-1350 error shape: `code` is what the UI's catalog translates,
    `detail` is the English sentence it falls back to when the key is absent."""
    return {
        "detail": (
            "The environment is starting. It will be ready in about five minutes."
            if waking
            else "The environment is being updated. It will be back shortly."
        ),
        "code": "front_door.coordinator_waking" if waking else "front_door.coordinator_updating",
        "params": {"retry_after_seconds": 120},
        "retry_after_seconds": 120,
    }


def _parse_head(request: bytes) -> tuple[str, str, dict[str, str]]:
    """The method, the target and the headers (names lower-cased) of these request bytes."""
    head = request.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    lines = head.split("\r\n")
    parts = lines[0].split(" ")
    method = parts[0].upper()
    target = parts[1] if len(parts) > 1 else ""
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return method, target, headers


def _wants_html(request: bytes) -> bool:
    """Whether these request bytes are a browser navigating, as opposed to the SPA calling an API.

    Port 443 carries both, so wake_style alone cannot decide: an HTML waking page handed to a
    fetch() is JSON.parse garbage, and the SPA falls back to the bare reason phrase ("Service
    Unavailable") instead of saying the instance is starting. This is the same discrimination
    ui_server.is_spa_navigation makes -- Sec-Fetch-Dest: document, or, for a UA that omits it, the
    GET + Accept: text/html pair.
    """
    method, _target, headers = _parse_head(request)
    dest = headers.get("sec-fetch-dest")
    if dest is not None:
        return dest == "document"
    return method == "GET" and "text/html" in headers.get("accept", "")


def _is_demo_path(path: str) -> bool:
    """Whether this path opens a demo (DEMO_PATHS)."""
    return path == "/demos" or path.startswith("/demos/") or path.startswith(DEMO_PATHS[1:])


def _names_a_demo(request: bytes) -> bool:
    """Whether these request bytes ask for a demo (DEMO_PATHS)."""
    parts = request.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
    path = parts[1].split("?", 1)[0] if len(parts) > 1 else ""
    return _is_demo_path(path)


def _from_own_origin(headers: dict[str, str]) -> bool:
    """Whether a request was sent by a page of this origin: its Origin is the https origin of its
    own Host, and its Sec-Fetch-Site, where the browser sends one, says same-origin. A browser
    sets both and a page cannot forge them; a client that does not run the page has no Origin."""
    host = headers.get("host", "")
    site = headers.get("sec-fetch-site", "same-origin")
    return bool(host) and headers.get("origin") == f"https://{host}" and site == "same-origin"


def _wake_request(port: int, request: bytes, peer: str) -> tuple[str, dict] | None:
    """The answer to the waking page's wake POST, waking what it asks for; None for any other
    request. Only the browser port serves the page, so only it takes the POST."""
    method, target, headers = _parse_head(request)
    path, _, query = target.partition("?")
    if method != "POST" or path != WAKE_PATH:
        return None
    if PORTS[port]["wake_style"] != "html" or not _from_own_origin(headers):
        log.info("refused a wake POST on :%s: not from the waking page's own origin", port)
        return "403 Forbidden", {"error": "not_same_origin"}
    page = urllib.parse.parse_qs(query).get("for", ["/"])[0]
    opens = opens_again_at(_is_demo_path(page))
    if opens is not None:
        log.info("refused a wake from %s: the day's hours are used up until %s", peer, opens)
        return "503 Service Unavailable", out_of_hours_json(opens)
    note_traffic(peer, 0, ran_page=True)
    trigger_wake()
    if _is_demo_path(page):
        wake_sandbox()
    return "202 Accepted", {"status": "waking"}


def _drain(tls: socket.socket) -> None:
    """Read whatever is left of the request before closing.

    A GraphQL call is a POST, and the first recv takes the headers -- the body often arrives in a
    later segment. Closing with unread bytes in the receive buffer makes the kernel send RST
    instead of FIN, and the browser reports a transport failure ("Failed to fetch") rather than
    the 503 that was just written, so the SPA never sees the waking message at all. Bounded by a
    short timeout and a byte cap: the point is a clean close, not reading an upload.
    """
    tls.settimeout(DRAIN_TIMEOUT)
    left = DRAIN_LIMIT
    try:
        while left > 0 and tls.recv(min(SPLICE_BUF, left)):
            left -= SPLICE_BUF
    except (OSError, ssl.SSLError):
        pass


def _serve_wake_response(client: socket.socket, port: int, peer: str) -> None:
    if not (TLS_CERT and TLS_KEY):
        # No TLS material in this deploy: a plaintext answer on an HTTPS port is
        # useless to the browser, so just close (the wake was already triggered).
        client.close()
        return
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(TLS_CERT, TLS_KEY)
    try:
        tls = ctx.wrap_socket(client, server_side=True)
        tls.settimeout(10)
        request = tls.recv(SPLICE_BUF)
        woke = _wake_request(port, request, peer)
        if woke is not None:
            code, answer = woke
            payload = json.dumps(answer).encode()
            tls.sendall(
                f"HTTP/1.1 {code}\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\nCache-Control: no-store\r\n"
                "Connection: close\r\n\r\n".encode()
                + payload
            )
            _drain(tls)
            tls.close()
            return
        waking = wake_text_applies()
        opens = opens_again_at(_names_a_demo(request)) if asleep() else None
        text = WAKING_TEXT if waking else UPDATING_TEXT
        if opens is not None:
            text = out_of_hours_text(opens)
        if PORTS[port]["wake_style"] == "html" and _wants_html(request):
            body = waking_page(text).encode()
            ctype = "text/html; charset=utf-8"
        else:
            body = json.dumps(
                waking_json(waking) if opens is None else out_of_hours_json(opens)
            ).encode()
            ctype = "application/json"
        tls.sendall(
            b"HTTP/1.1 503 Service Unavailable\r\n"
            b"Retry-After: 120\r\n"
            b"Cache-Control: no-store\r\n"
            + f"Content-Type: {ctype}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        _drain(tls)
        tls.close()
    except (OSError, ssl.SSLError) as exc:
        log.debug("wake page handshake failed on :%s: %s", port, exc)
        try:
            client.close()
        except OSError:
            pass


def _status_payload() -> dict:
    from concurrent.futures import ThreadPoolExecutor

    with _state_lock:
        idle = time.monotonic() - _last_activity
    status = coordinator_status(fresh=True)
    if status == "RUNNING":
        # Probe concurrently: SYNs to a stopped/booting VM hang the full timeout,
        # and 7 sequential probes would push /status past typical client limits.
        def probe(port: int) -> bool:
            # Same definition of "up" the proxy routes on, so all_up means a client sent here now
            # gets the site rather than the app's own cannot-connect page.
            if PORTS[port]["wake_style"] in ("html", "json"):
                return _backend_ready(port)
            backend = _backend_connect(port, timeout=1.5)
            if backend:
                backend.close()
            return backend is not None

        with ThreadPoolExecutor(max_workers=len(PORTS)) as pool:
            ports = dict(zip((str(p) for p in sorted(PORTS)), pool.map(probe, sorted(PORTS))))
    else:
        ports = {str(p): False for p in sorted(PORTS)}
    return {
        "coordinator": status,
        "ports": ports,
        "all_up": all(ports.values()),
        "idle_seconds": int(idle),
    }


def _pgwire_error(message: str) -> bytes:
    """A pgwire FATAL ErrorResponse: cannot_connect_now (57P03), with this message."""
    fields = b"".join(
        tag + value.encode() + b"\x00"
        for tag, value in ((b"S", "FATAL"), (b"V", "FATAL"), (b"C", "57P03"), (b"M", message))
    )
    body = fields + b"\x00"
    return b"E" + struct.pack("!i", 4 + len(body)) + body


def _refuse_raw(client: socket.socket, port: int) -> None:
    """Refuse a raw protocol client of a sleeping coordinator, saying why where it can be said.

    A protocol port cannot show the waking page, so it never wakes the coordinator. pgwire is
    answered in its own protocol (its client reads the message out); Bolt, Flight and gRPC need
    framing this proxy does not speak, so they are closed and the journal says why.
    """
    kind = "unrecognised"
    try:
        client.settimeout(REFUSE_READ_SECONDS)
        opening = client.recv(8)
        if len(opening) == 8:
            _length, code = struct.unpack("!ii", opening)
            if code in (PG_SSL_REQUEST, PG_GSSENC_REQUEST):
                kind = "pgwire"
                client.sendall(b"N")  # no TLS here: the startup follows in the clear
                client.recv(SPLICE_BUF)
                client.sendall(_pgwire_error(ASLEEP_PGWIRE_MESSAGE))
            elif code == PG_PROTOCOL_3:
                kind = "pgwire"
                client.sendall(_pgwire_error(ASLEEP_PGWIRE_MESSAGE))
    except OSError as exc:
        log.debug("refusing a client on :%s: %s", port, exc)
    # What the client sent past its opening is read first, or the close is an RST and the client
    # reports a reset instead of the message just written (see _drain).
    _drain(client)
    log.info(
        "refused a %s client on :%s: coordinator asleep, and a protocol connection does not wake "
        "it (the waking page does)",
        kind,
        port,
    )
    try:
        client.close()
    except OSError:
        pass


def _serve_status(client: socket.socket) -> None:
    """Authenticated wake/verify endpoint: GET /status, POST /wake (Bearer token)."""
    import hmac

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(TLS_CERT, TLS_KEY)
    try:
        tls = ctx.wrap_socket(client, server_side=True)
        tls.settimeout(10)
        raw = tls.recv(SPLICE_BUF).decode("latin-1")
        request_line = raw.split("\r\n", 1)[0]
        method, path = request_line.split(" ")[0:2]
        auth = ""
        for line in raw.split("\r\n"):
            if line.lower().startswith("authorization:"):
                auth = line.split(":", 1)[1].strip()
        supplied = auth.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied, STATUS_TOKEN):
            code, body = "401 Unauthorized", {"error": "invalid_token"}
        elif method == "GET" and path == "/status":
            code, body = "200 OK", _status_payload()
        elif method == "POST" and path == "/wake":
            trigger_wake()
            code, body = "202 Accepted", {"status": coordinator_status(fresh=True)}
        else:
            code, body = "404 Not Found", {"error": "unknown_route"}
        payload = json.dumps(body).encode()
        tls.sendall(
            f"HTTP/1.1 {code}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(payload)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        tls.close()
    except (OSError, ssl.SSLError, ValueError) as exc:
        log.debug("status endpoint request failed: %s", exc)
        try:
            client.close()
        except OSError:
            pass


def _listen_status() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", STATUS_PORT))
    srv.listen(16)
    log.info("status/wake endpoint on :%s", STATUS_PORT)
    while True:
        client, _ = srv.accept()
        threading.Thread(target=_serve_status, args=(client,), daemon=True).start()


def _handle(client: socket.socket, port: int, peer: str) -> None:
    # A connection from outside activity_cidrs (the CIDRs the firewall admits) is served whatever
    # is already up and nothing more: it neither starts the coordinator nor resets its idle clock.
    # On the public deployment every address is inside, so every visitor wakes it.
    activity = counts_as_activity(peer)
    if PORTS[port]["wake_style"] in ("html", "json"):
        # Readiness on an HTTPS port is /health, not an accept: see _backend_ready. A port that
        # accepts but is not serving still gets the waking page, and still triggers the wake —
        # the box may be RUNNING with the app mid-boot, where trigger_wake is a no-op.
        if _https_ready(port):
            backend = _backend_connect(port)
            if backend:
                _splice(client, backend, activity, peer)
                return
        if not activity:
            client.close()
            return
        # No wake here: only the waking page's own script asks for one (_wake_request), so a
        # client that does not run the page -- a scanner probing the port -- wakes nothing.
        # The 503 this proxy answers itself, never the app's: why, for the next one to be read
        # from the journal (a slow /health on a RUNNING box once gave a walk one with no trace).
        why, took = _health_why.get(port, ("not probed", 0.0))
        log.warning(
            "503 on :%s to %s: /health %s (%.1fs); coordinator %s, %s",
            port,
            peer,
            why,
            took,
            _status_cache[0] or "unknown",
            "waking from idle" if waking_from_idle() else "not woken by this proxy",
        )
        _serve_wake_response(client, port, peer)
        return
    backend = _backend_connect(port)
    if backend:
        _splice(client, backend, activity, peer)
        return
    if not activity:
        client.close()
        return
    # A protocol port cannot show the waking page, so it wakes nothing: asleep, the client is
    # refused and told how to wake it; waking or being updated, it is held until the coordinator
    # accepts, then spliced.
    if asleep():
        _refuse_raw(client, port)
        return
    deadline = time.monotonic() + WAKE_HOLD_SECONDS
    while time.monotonic() < deadline:
        time.sleep(3)
        backend = _backend_connect(port)
        if backend:
            _splice(client, backend, activity, peer)
            return
    client.close()


def _listen(port: int) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(128)
    log.info("listening on :%s (%s)", port, PORTS[port]["wake_style"])
    while True:
        client, addr = srv.accept()
        threading.Thread(target=_handle, args=(client, port, addr[0]), daemon=True).start()


def idle_stop_due() -> float | None:
    """Seconds idle when the coordinator should be suspended now, else None.

    Split out of the reaper loop so the decision — the part that costs a live cluster when it
    is wrong — is observable without waiting 60 seconds per tick. Four things veto a stop: a
    connection in flight, too little idle time, a coordinator that is not running, and the boot
    grace after a wake we triggered.
    """
    with _state_lock:
        busy = _active_conns > 0
        idle_for = time.monotonic() - _last_activity
    if busy or idle_for < IDLE_STOP_SECONDS:
        return None
    if coordinator_status(fresh=True) != "RUNNING":
        return None
    # Grace: never stop a box that just booted (its own start counts from
    # the wake we triggered, which reset _last_activity via the splice).
    with _state_lock:
        if time.monotonic() - _last_start_call < BOOT_GRACE_SECONDS:
            return None
    # A box cannot have been idle for longer than it has been up. Without this the counter
    # kept running across the stop, so a start from anywhere but this proxy — an operator
    # deploying with `gcloud compute instances start` or `reset` — was already past the idle
    # threshold at boot and got stopped on the next tick, mid startup script.
    uptime = coordinator_uptime_seconds()
    if uptime < IDLE_STOP_SECONDS:
        return None
    # Idle since its last counted traffic or its start, whichever is later: a box started from
    # elsewhere had no traffic through here before it, and the log said "idle 19097s" of one up
    # for half an hour.
    return min(idle_for, uptime)


def reap_idle() -> None:
    """Suspend the coordinator if it is idle (idle_stop_due), as the sandbox VM suspends itself
    (provisa.scheduler.jobs.stop_idle_sandbox_vm), never stop it: a stopped coordinator booted the
    VM, its containers and the API's lifespan again on the next hit (minutes), where a suspended
    one resumes them as they were (REQ-2006). trigger_wake resumes it (wake_verb).

    Google can accept a suspend and then not do it (UNSUPPORTED_OPERATION, 2026-12-13 to 12-24), so
    the instance itself is watched until it is down; one still up is stopped, which ends the bill. A
    failed call is the log's; the next tick asks again."""
    try:
        idle_for = idle_stop_due()
        if idle_for is None:
            return
        log.info("idle %.0fs >= %ss; suspending %s", idle_for, IDLE_STOP_SECONDS, INSTANCE)
        _compute_api("POST", f"instances/{INSTANCE}/suspend")
        if went_down():
            return
        # Someone may have come back to it meanwhile: then it is in use, not refusing.
        if idle_stop_due() is None:
            return
        log.error("%s did not suspend in %.0fs; stopping it", INSTANCE, SUSPEND_WAIT_SECONDS)
        _compute_api("POST", f"instances/{INSTANCE}/stop")
        if not went_down():
            log.error("%s is still up after a suspend and a stop", INSTANCE)
    except urllib.error.URLError as exc:
        log.error("idle suspend failed: %s", exc)


def went_down() -> bool:
    """Watch the coordinator until it is down (True), or SUSPEND_WAIT_SECONDS pass (False)."""
    deadline = time.monotonic() + SUSPEND_WAIT_SECONDS
    while time.monotonic() < deadline:
        if coordinator_status(fresh=True) in ("SUSPENDED", "STOPPED", "TERMINATED"):
            return True
        time.sleep(SUSPEND_POLL_SECONDS)
    return False


def _idle_reaper() -> None:
    while True:
        time.sleep(60)
        reap_idle()


def main() -> None:
    for port in PORTS:
        threading.Thread(target=_listen, args=(port,), daemon=True).start()
    if STATUS_TOKEN and TLS_CERT and TLS_KEY:
        threading.Thread(target=_listen_status, daemon=True).start()
    threading.Thread(target=_idle_reaper, daemon=True).start()
    log.info(
        "front-door up: backend=%s ports=%s idle_suspend=%ss",
        BACKEND_HOST,
        sorted(PORTS),
        IDLE_STOP_SECONDS,
    )
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main())
