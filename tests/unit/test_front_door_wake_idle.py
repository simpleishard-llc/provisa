# Copyright (c) 2026 Kenneth Stott
# Canary: 4d90b6e2-7c15-4a38-91f6-05e83b2c7a41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1333 / REQ-1334: the front door's wake and idle-stop decisions.

Both directions cost real money when they are wrong, and neither is cheap to observe in place:
a missed stop bills a coordinator all night, a spurious stop kills a cluster someone is querying,
and a wake storm hammers the Compute API with start calls for a box that is already booting.

The proxy runs on a bare e2-micro with no framework, reading its config at import — so the module
is loaded here against a config written for the test, and the decisions are called directly. The
socket plumbing around them is what the deployed lane exercises.
"""

# Requirements: REQ-1333, REQ-1334

from __future__ import annotations

import datetime
import importlib.util
import json
import re
import sys
import time

from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
PROXY_PATH = REPO / "terraform/gcp-saas/front-door/proxy.py"

CONFIG = {
    "project": "provisa-cloud",
    "zone": "us-east1-b",
    "instance": "coordinator",
    "sandbox_instance": "sandbox",
    "backend_host": "10.0.0.2",
    "ports": {"5432": {"wake_style": "raw"}, "443": {"wake_style": "html"}},
    "status_port": 9443,
    "status_token": "s3cr3t-token",
    "idle_stop_minutes": 60,
    "activity_cidrs": ["10.9.0.0/16"],
    "boot_grace_seconds": 300,
    "tls_cert": "/etc/ssl/front-door.crt",
    "tls_key": "/etc/ssl/front-door.key",
}


@pytest.fixture
def proxy(tmp_path, monkeypatch):
    """The proxy module, loaded against a test config, with the Compute API recorded."""
    return _load_proxy(tmp_path, monkeypatch, CONFIG)


def _load_proxy(tmp_path, monkeypatch, config):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config))

    source = PROXY_PATH.read_text().replace(
        'CONFIG_PATH = "/etc/provisa-front-door/config.json"',
        f'CONFIG_PATH = "{config_file}"',
    )
    module_path = tmp_path / "front_door_proxy.py"
    module_path.write_text(source)
    # The waking page's renderer sits beside the proxy, as terraform writes it.
    (tmp_path / "binary-streams.js").write_text(
        (PROXY_PATH.parent / "binary-streams.js").read_text()
    )

    spec = importlib.util.spec_from_file_location("front_door_proxy_under_test", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "front_door_proxy_under_test", module)
    spec.loader.exec_module(module)

    calls: list[tuple[str, str]] = []
    status = {"value": "RUNNING"}
    obeys = {"value": True}  # False: Google accepts a suspend and does not do it
    # Uptime is read off the instance's own lastStartTimestamp, in wall-clock time, so the
    # fixture holds how long the box has been up and renders the timestamp from it.
    uptime = {"seconds": 10 * 24 * 3600.0}
    # Seconds since the instance last resumed from a suspend; None: never resumed (the Compute API
    # then has no lastResumeTimestamp).
    resumed = {"seconds": None}

    def _compute_api(method, path):
        calls.append((method, path))
        if method == "POST" and path.endswith("/suspend") and obeys["value"]:
            status.update(value="SUSPENDED")
        now = datetime.datetime.now(datetime.timezone.utc)
        started = now - datetime.timedelta(seconds=uptime["seconds"])
        found = {"status": status["value"], "lastStartTimestamp": started.isoformat()}
        if resumed["seconds"] is not None:
            found["lastResumeTimestamp"] = (
                now - datetime.timedelta(seconds=resumed["seconds"])
            ).isoformat()
        return found

    monkeypatch.setattr(module, "_compute_api", _compute_api)
    module.calls = calls  # pyright: ignore[reportAttributeAccessIssue]
    module.set_status = lambda v: status.update(value=v)  # pyright: ignore[reportAttributeAccessIssue]
    module.set_obeys = lambda v: obeys.update(value=v)  # pyright: ignore[reportAttributeAccessIssue]
    module.set_uptime = lambda s: uptime.update(seconds=s)  # pyright: ignore[reportAttributeAccessIssue]
    module.set_resumed = lambda s: resumed.update(seconds=s)  # pyright: ignore[reportAttributeAccessIssue]
    module._status_cache = ("", 0.0)  # pyright: ignore[reportAttributeAccessIssue]
    limits = tmp_path / "cost-guard.json"
    limits.write_text(json.dumps({"daily_max_hours": {"coordinator": 8, "sandbox": 6}}))
    monkeypatch.setattr(module, "GUARD_CONFIG_PATH", limits)
    monkeypatch.setattr(module, "GUARD_STATE_PATH", tmp_path / "state.json")
    return module


def _clock(monkeypatch, module, now):
    own = {**vars(module.time), "monotonic": lambda: now}
    # The module's own clock, not the process's: every other thread keeps the real one.
    monkeypatch.setattr(module, "time", SimpleNamespace(**own))


# --- wake (REQ-1334) --------------------------------------------------------------------------


def test_a_wake_starts_a_stopped_coordinator(proxy):
    proxy.set_status("TERMINATED")

    proxy.trigger_wake()

    assert ("POST", "instances/coordinator/start") in proxy.calls


@pytest.mark.parametrize(
    "status, verb", [("TERMINATED", "start"), ("STOPPED", "start"), ("SUSPENDED", "resume")]
)
def test_every_stopped_state_is_wakeable(proxy, status, verb):
    """A suspended instance is resumed: the Compute API refuses to start one."""
    proxy.set_status(status)

    proxy.trigger_wake()

    assert ("POST", f"instances/coordinator/{verb}") in proxy.calls


@pytest.mark.parametrize("status", ["RUNNING", "STAGING", "PROVISIONING"])
def test_a_coordinator_that_is_up_or_coming_up_is_not_started_again(proxy, status):
    """A start against a booting instance is an API error, and against a running one it is a
    request to restart the cluster someone is using."""
    proxy.set_status(status)

    proxy.trigger_wake()

    assert ("POST", "instances/coordinator/start") not in proxy.calls


def test_a_burst_of_traffic_produces_one_start_call(proxy, monkeypatch):
    """Every connection on every port hits wake while the box boots. Without the debounce that
    is one Compute API start per client, for ninety seconds."""
    proxy.set_status("TERMINATED")
    _clock(monkeypatch, proxy, 1000.0)

    proxy.trigger_wake()
    _clock(monkeypatch, proxy, 1000.0 + proxy.START_DEBOUNCE_SECONDS - 1)
    proxy.trigger_wake()
    proxy.trigger_wake()

    starts = [c for c in proxy.calls if c == ("POST", "instances/coordinator/start")]
    assert len(starts) == 1


def test_a_wake_after_the_debounce_window_starts_again(proxy, monkeypatch):
    """The debounce must not become a latch — a box that stopped again has to be wakeable."""
    proxy.set_status("TERMINATED")
    _clock(monkeypatch, proxy, 1000.0)
    proxy.trigger_wake()

    _clock(monkeypatch, proxy, 1000.0 + proxy.START_DEBOUNCE_SECONDS + 1)
    proxy._status_cache = ("", 0.0)
    proxy.trigger_wake()

    starts = [c for c in proxy.calls if c == ("POST", "instances/coordinator/start")]
    assert len(starts) == 2


def test_a_failing_compute_api_does_not_take_the_front_door_down(proxy):
    """The proxy is the only thing listening; an exception out of wake would drop the port."""
    import urllib.error

    proxy.set_status("TERMINATED")

    def _boom(method, path):
        raise urllib.error.URLError("compute API unreachable")

    proxy._compute_api = _boom
    proxy.trigger_wake()  # must not raise


# --- status (REQ-1334) ------------------------------------------------------------------------


def test_status_reports_the_coordinator_ports_and_idle_time(proxy, monkeypatch):
    monkeypatch.setattr(proxy, "_backend_connect", lambda port, timeout=None: None)
    _clock(monkeypatch, proxy, 5000.0)
    proxy._last_activity = 4400.0

    payload = proxy._status_payload()

    assert payload["coordinator"] == "RUNNING"
    assert set(payload["ports"]) == {"443", "5432"}
    assert payload["all_up"] is False
    assert payload["idle_seconds"] == 600


def test_status_does_not_probe_the_ports_of_a_stopped_coordinator(proxy, monkeypatch):
    """A SYN to a stopped VM hangs for the full timeout; seven of them make /status time out."""
    probed: list[int] = []

    def _connect(port, timeout=None):
        probed.append(port)
        return None

    monkeypatch.setattr(proxy, "_backend_connect", _connect)
    proxy.set_status("TERMINATED")

    payload = proxy._status_payload()

    assert probed == []
    assert payload["ports"] == {"443": False, "5432": False}
    assert payload["all_up"] is False


def test_status_reads_the_coordinator_state_fresh_rather_than_from_cache(proxy):
    """/status is what an operator polls while waiting for a wake; a ten-second cache would
    report TERMINATED after the box came up."""
    proxy.set_status("TERMINATED")
    proxy._status_payload()
    proxy.set_status("RUNNING")

    assert proxy._status_payload()["coordinator"] == "RUNNING"


# --- idle stop (REQ-1333) ---------------------------------------------------------------------


def test_a_coordinator_idle_past_the_window_is_stopped(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 100_000.0 - proxy.IDLE_STOP_SECONDS - 1
    proxy._last_start_call = 0.0
    proxy._active_conns = 0

    assert proxy.idle_stop_due() is not None


def test_a_coordinator_inside_the_idle_window_is_left_running(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 100_000.0 - proxy.IDLE_STOP_SECONDS + 60
    proxy._last_start_call = 0.0
    proxy._active_conns = 0

    assert proxy.idle_stop_due() is None


def test_an_open_connection_vetoes_the_stop(proxy, monkeypatch):
    """A long-running query holds a spliced connection with no new bytes for minutes. Stopping
    the coordinator under it kills the query."""
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 0.0
    proxy._last_start_call = 0.0
    proxy._active_conns = 1

    assert proxy.idle_stop_due() is None


def test_a_box_still_inside_its_boot_grace_is_not_stopped(proxy, monkeypatch):
    """We woke it seconds ago; its own boot has not yet produced the traffic that would reset
    the idle clock, so without the grace the reaper stops what it just started."""
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 0.0
    proxy._active_conns = 0
    proxy._last_start_call = 100_000.0 - proxy.BOOT_GRACE_SECONDS + 10

    assert proxy.idle_stop_due() is None


def test_a_box_started_outside_the_front_door_is_not_stopped_at_boot(proxy, monkeypatch):
    """An operator deploying with `gcloud compute instances start` leaves _last_start_call and
    _last_activity untouched, so the box was already past the idle window the moment it came up
    and the reaper stopped it mid startup script. Uptime bounds how long it can have been idle."""
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 0.0
    proxy._active_conns = 0
    proxy._last_start_call = 0.0
    proxy.set_uptime(30.0)

    assert proxy.idle_stop_due() is None


def test_a_box_up_longer_than_the_idle_window_is_still_stopped(proxy, monkeypatch):
    """The uptime bound must not become a latch that keeps a genuinely idle box billing."""
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 100_000.0 - proxy.IDLE_STOP_SECONDS - 1
    proxy._active_conns = 0
    proxy._last_start_call = 0.0
    proxy.set_uptime(proxy.IDLE_STOP_SECONDS + 60)

    assert proxy.idle_stop_due() is not None


def test_a_box_started_elsewhere_is_idle_from_its_start_not_from_traffic_before_it(
    proxy, monkeypatch
):
    """Its last counted traffic was hours before it was started (a deploy's start): the idle time
    the stop is logged with is the time it has been up."""
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 0.0
    proxy._active_conns = 0
    proxy._last_start_call = 0.0
    proxy.set_uptime(proxy.IDLE_STOP_SECONDS + 60)

    assert proxy.idle_stop_due() == pytest.approx(proxy.IDLE_STOP_SECONDS + 60, abs=5)


def test_a_coordinator_that_is_already_stopped_is_not_stopped_again(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 0.0
    proxy._active_conns = 0
    proxy._last_start_call = 0.0
    proxy.set_status("TERMINATED")

    assert proxy.idle_stop_due() is None


def _idle(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 100_000.0 - proxy.IDLE_STOP_SECONDS - 1
    proxy._last_start_call = 0.0
    proxy._active_conns = 0


def test_an_idle_coordinator_is_suspended_not_stopped(proxy, monkeypatch):
    """REQ-2006: stopped, the coordinator booted the VM, its containers and the API's lifespan
    again on the next hit (minutes); suspended, it resumes them as they were."""
    _idle(proxy, monkeypatch)

    proxy.reap_idle()

    assert ("POST", "instances/coordinator/suspend") in proxy.calls
    assert ("POST", "instances/coordinator/stop") not in proxy.calls


def test_a_coordinator_in_use_is_not_suspended(proxy, monkeypatch):
    _idle(proxy, monkeypatch)
    proxy._active_conns = 1

    proxy.reap_idle()

    assert not [c for c in proxy.calls if c[0] == "POST"]


def test_a_failing_suspend_call_does_not_take_the_reaper_down(proxy, monkeypatch):
    _idle(proxy, monkeypatch)

    def _refuse(method, path):
        if method == "POST":
            raise proxy.urllib.error.URLError("compute api unreachable")
        return {"status": "RUNNING", "lastStartTimestamp": "2026-01-01T00:00:00+00:00"}

    monkeypatch.setattr(proxy, "_compute_api", _refuse)

    proxy.reap_idle()  # logged, and the next tick asks again


def test_a_suspended_coordinator_is_resumed_and_a_stopped_one_started(proxy, monkeypatch):
    """REQ-2006: the idle coordinator is suspended, and the Compute API refuses to start a
    suspended instance; a deploy's or an operator's stop leaves it TERMINATED, and that is
    started."""
    proxy.set_status("SUSPENDED")
    proxy.trigger_wake()
    assert ("POST", "instances/coordinator/resume") in proxy.calls
    assert ("POST", "instances/coordinator/start") not in proxy.calls

    proxy.calls.clear()
    _clock(monkeypatch, proxy, time.monotonic() + proxy.START_DEBOUNCE_SECONDS + 1)
    proxy.set_status("TERMINATED")
    proxy.trigger_wake()
    assert ("POST", "instances/coordinator/start") in proxy.calls
    assert ("POST", "instances/coordinator/resume") not in proxy.calls


def test_a_box_resumed_elsewhere_is_not_suspended_again_at_once(proxy, monkeypatch):
    """A resume leaves lastStartTimestamp at the boot before the suspend: up ten days by that, the
    box resumed seconds ago (by a deploy or an operator) would be suspended on the next tick. It
    came up at its resume."""
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 0.0
    proxy._active_conns = 0
    proxy._last_start_call = 0.0
    proxy.set_uptime(10 * 24 * 3600.0)
    proxy.set_resumed(30.0)

    assert proxy.idle_stop_due() is None

    proxy.set_resumed(proxy.IDLE_STOP_SECONDS + 60)
    assert proxy.idle_stop_due() == pytest.approx(proxy.IDLE_STOP_SECONDS + 60, abs=5)


def test_a_raw_client_is_held_while_a_page_wakes_the_coordinator(proxy, monkeypatch):
    """A protocol client that arrives while a visitor's page is waking the coordinator is held
    until it accepts, then spliced: it waits on the wake, it does not make one."""
    accepted = iter([None, None, object()])
    woke: list[bool] = []
    spliced: list[object] = []
    monkeypatch.setattr(proxy, "trigger_wake", lambda: woke.append(True))
    monkeypatch.setattr(proxy, "waking_from_idle", lambda: True)
    monkeypatch.setattr(proxy, "_backend_connect", lambda p, timeout=None: next(accepted))
    monkeypatch.setattr(proxy, "_splice", lambda c, b, a, _peer: spliced.append(b))
    monkeypatch.setattr(proxy.time, "sleep", lambda s: None)
    proxy.set_status("SUSPENDED")

    proxy._handle(_FakeClient(), 5432, "10.9.0.4")

    assert woke == []
    assert len(spliced) == 1


def test_the_idle_window_comes_from_the_configured_minutes(proxy):
    assert proxy.IDLE_STOP_SECONDS == CONFIG["idle_stop_minutes"] * 60


# --- whose traffic counts (REQ-1333) ----------------------------------------------------------
#
# The shared IP takes unsolicited connections from the internet all day. Each one reached the
# splice, reset the idle clock, and — while the box was stopped — started it: a coordinator meant
# to scale to zero billed as a 24/7 VM. Only the CIDRs the firewall admits vote on its lifetime.


@pytest.mark.parametrize("peer", ["10.9.0.4", "10.9.255.255"])
def test_an_admitted_client_counts_as_activity(proxy, peer):
    assert proxy.counts_as_activity(peer) is True


@pytest.mark.parametrize("peer", ["10.8.0.4", "45.33.32.156"])
def test_a_client_outside_the_admitted_range_does_not(proxy, peer):
    assert proxy.counts_as_activity(peer) is False


def _dead_pair():
    """A socket whose peer is already closed, so a splice returns on the first read."""
    import socket as _socket

    near, far = _socket.socketpair()
    far.close()
    return near


def test_a_splice_from_an_unadmitted_client_leaves_the_idle_clock_alone(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 1.0

    proxy._splice(_dead_pair(), _dead_pair(), False)

    assert proxy._last_activity == 1.0


def test_a_splice_from_an_admitted_client_resets_the_idle_clock(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 1.0

    proxy._splice(_dead_pair(), _dead_pair(), True)

    assert proxy._last_activity == 100_000.0


def test_a_coordinator_this_proxy_woke_is_waking_from_idle(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 1000.0)
    proxy.set_status("TERMINATED")
    proxy.trigger_wake()
    _clock(monkeypatch, proxy, 1000.0 + proxy.BOOT_GRACE_SECONDS - 1)
    assert proxy.waking_from_idle() is True


def test_a_coordinator_started_elsewhere_is_being_updated(proxy, monkeypatch):
    """A deploy, an upgrade's first launch or an operator's reset restarts a box this proxy never
    started: the page says it is being updated, not that it scaled to zero while idle."""
    _clock(monkeypatch, proxy, 1000.0)
    proxy.set_status("RUNNING")
    proxy.trigger_wake()  # asked to wake, but the box is already running: no start is issued
    assert proxy.waking_from_idle() is False


def test_a_wake_long_past_its_boot_grace_no_longer_counts(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 1000.0)
    proxy.set_status("TERMINATED")
    proxy.trigger_wake()
    _clock(monkeypatch, proxy, 1000.0 + proxy.BOOT_GRACE_SECONDS + 1)
    assert proxy.waking_from_idle() is False


@pytest.mark.parametrize(
    "waking,heading,code",
    [
        (True, "Waking your instance", "front_door.coordinator_waking"),
        (False, "Updating your instance", "front_door.coordinator_updating"),
    ],
)
def test_the_page_and_the_api_answer_say_which(proxy, monkeypatch, waking, heading, code):
    monkeypatch.setattr(proxy, "waking_from_idle", lambda: waking)
    html = proxy.WAKE_HTML.replace(
        "__HEADING__", (proxy.WAKING_TEXT if waking else proxy.UPDATING_TEXT)[0]
    )
    assert heading in html and "__HEADING__" not in html

    sent: list[bytes] = []

    class _Tls:
        def settimeout(self, _t):
            pass

        def recv(self, _n):
            return b"GET /x HTTP/1.1\r\nAccept: application/json\r\n\r\n"

        def sendall(self, data):
            sent.append(data)

        def close(self):
            pass

    class _Ctx:
        def load_cert_chain(self, *_a):
            pass

        def wrap_socket(self, *_a, **_k):
            return _Tls()

    monkeypatch.setattr(proxy.ssl, "SSLContext", lambda *_a: _Ctx())
    monkeypatch.setattr(proxy, "_drain", lambda _tls: None)
    proxy._serve_wake_response(object(), 443, "10.9.0.7")
    body = json.loads(sent[0].split(b"\r\n\r\n", 1)[1])
    assert body["code"] == code


def test_the_waking_page_draws_binary_streams_from_one_sprite(proxy):
    """The page inlines the one renderer the app's splash also runs, and starts it on its own
    canvas, converging on the mark and fading over the card's text."""
    shared = (Path(proxy.__file__).resolve().parent / "binary-streams.js").read_text()
    assert shared == (REPO / "provisa-ui" / "splash" / "binary-streams.js").read_text()
    html = proxy.WAKE_HTML
    assert shared in html and "__BINARY_STREAMS__" not in html
    # 0 and 1 are rendered once into an offscreen sprite; frames only copy from it.
    assert 'sc.fillText(b ? "1" : "0"' in shared
    assert shared.count("fillText(") == 1
    assert "ctx.drawImage(" in shared and "sprite," in shared
    assert "provisaBinaryStreams(canvas,{" in html
    assert "avoid:function(){return card;}" in html
    # Self-contained: the front door serves this with the coordinator down.
    assert "http://" not in html and "https://" not in html and "@font-face" not in html


def test_reduced_motion_gets_one_static_frame(proxy):
    html = proxy.WAKE_HTML
    assert 'reduce:window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)")' in html
    shared = (Path(proxy.__file__).resolve().parent / "binary-streams.js").read_text()
    start = shared.index("if (options.reduce) {")
    static = shared[start : shared.index("return", start)]
    assert "render(1);" in static
    assert "requestAnimationFrame" not in static
    # The canvas stays visible under reduced motion; only the logo's rise is turned off.
    assert "#wake-canvas{display:none}" not in html


class _FakeClient:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


@pytest.mark.parametrize("port,ready", [(443, False), (5432, None)])
def test_an_unadmitted_client_cannot_start_a_stopped_coordinator(proxy, monkeypatch, port, ready):
    """Waking is the expensive half: a port scan should not buy an hour of VM time."""
    woke: list[bool] = []
    monkeypatch.setattr(proxy, "trigger_wake", lambda: woke.append(True))
    monkeypatch.setattr(proxy, "_https_ready", lambda p: False)
    monkeypatch.setattr(proxy, "_backend_connect", lambda p, timeout=None: ready)
    client = _FakeClient()

    proxy._handle(client, port, "45.33.32.156")

    assert woke == []
    assert client.closed is True


def test_an_admitted_client_gets_the_waking_page_that_may_wake_the_coordinator(proxy, monkeypatch):
    """The scoping must not become a latch that leaves the operator unable to wake the box: an
    admitted browser is answered with the page, whose wake POST is honoured."""
    answered: list[int] = []
    monkeypatch.setattr(proxy, "_https_ready", lambda p: False)
    monkeypatch.setattr(proxy, "_serve_wake_response", lambda c, p, _peer: answered.append(p))

    proxy._handle(_FakeClient(), 443, "10.9.0.4")

    assert answered == [443]


# --- readiness (REQ-1333) ---------------------------------------------------------------------
#
# The UI container binds its port the moment it restarts, while the API's lifespan is still
# running. Routing on the accept handed the browser an SPA whose every call was refused, so the
# site reported it could not reach Provisa — between the waking page and a working site.


def _self_signed(tmp_path, stem: str):
    """A self-signed cert/key pair on disk, returned as ``(cert_file, key_file)``.

    The name is not 127.0.0.1, which is the deployed shape too: the coordinator's cert is for the
    public hostname and the front door dials its internal address.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "cloud.provisa.test")])
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    cert_file = tmp_path / f"{stem}.crt"
    key_file = tmp_path / f"{stem}.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


def _tls_backend(tmp_path, responder):
    """A TLS listener on localhost answering each request with ``responder(request)``.

    Returns ``(port, requests)``.
    """
    import socket as _socket
    import ssl as _ssl
    import threading as _threading

    cert_file, key_file = _self_signed(tmp_path, "backend")

    srv = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]
    ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_file), str(key_file))
    requests: list[str] = []

    def serve():
        while True:
            try:
                raw, _ = srv.accept()
            except OSError:
                return
            try:
                with ctx.wrap_socket(raw, server_side=True) as tls:
                    tls.settimeout(5)
                    requests.append(tls.recv(65536).decode("latin-1"))
                    tls.sendall(responder(requests[-1]))
            except OSError:
                continue

    _threading.Thread(target=serve, daemon=True).start()
    return port, requests


def _http(status: str, body: bytes = b"") -> bytes:
    return (
        f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )


@pytest.fixture
def local_backend(proxy, monkeypatch):
    """Point the proxy's backend at localhost so a real TLS probe can be answered."""
    monkeypatch.setattr(proxy, "BACKEND_HOST", "127.0.0.1")
    proxy._health_cache.clear()
    return proxy


def test_a_port_that_answers_health_is_ready(local_backend, tmp_path):
    port, requests = _tls_backend(tmp_path, lambda _r: _http("200 OK", b'{"status":"ok"}'))
    local_backend.PORTS[port] = {"wake_style": "html"}

    assert local_backend._backend_ready(port) is True
    assert requests[0].startswith("GET /health ")


def test_a_port_that_accepts_but_is_not_serving_yet_is_not_ready(local_backend, tmp_path):
    """This is the state the middle attempt landed in: the socket is open, the app is not up."""
    port, _ = _tls_backend(tmp_path, lambda _r: _http("503 Service Unavailable"))
    local_backend.PORTS[port] = {"wake_style": "html"}

    assert local_backend._backend_ready(port) is False


def test_a_port_nothing_listens_on_is_not_ready(local_backend):
    port = 9  # discard; nothing accepts
    local_backend.PORTS[port] = {"wake_style": "html"}
    assert local_backend._backend_ready(port) is False


def test_readiness_is_cached_across_the_connections_of_one_page_load(local_backend, tmp_path):
    """A browser opens several connections per document; a probe on each would multiply the
    latency of every request the front door forwards."""
    port, requests = _tls_backend(tmp_path, lambda _r: _http("200 OK"))
    local_backend.PORTS[port] = {"wake_style": "html"}

    for _ in range(5):
        assert local_backend._backend_ready(port) is True
    assert len(requests) == 1


def test_readiness_is_re_probed_once_the_cache_expires(local_backend, tmp_path, monkeypatch):
    answers = ["503 Service Unavailable", "200 OK"]
    port, _ = _tls_backend(tmp_path, lambda _r: _http(answers.pop(0) if answers else "200 OK"))
    local_backend.PORTS[port] = {"wake_style": "html"}
    now = [1000.0]
    own = {**vars(time), "monotonic": lambda: now[0]}
    monkeypatch.setattr(local_backend, "time", SimpleNamespace(**own))

    assert local_backend._backend_ready(port) is False
    now[0] += local_backend.HEALTH_CACHE_TTL + 1
    assert local_backend._backend_ready(port) is True


def test_a_raw_protocol_port_is_still_judged_by_the_accept(proxy, monkeypatch):
    """Bolt, pgwire and Flight speak no HTTP, so there is nothing to ask them for."""
    probed: list[int] = []

    def _connect(port, timeout=None):
        probed.append(port)
        return None

    monkeypatch.setattr(proxy, "_backend_connect", _connect)
    proxy._status_payload()
    assert 5432 in probed


# --- one bad sample is not an outage (REQ-1333) ------------------------------------------------
# _backend_ready is a single connect/request/recv. A GC pause in the app or a momentary accept
# backlog answers NO for a site that is serving, and the NO is then cached — so every connection
# in that window gets the waking page and the SPA's calls fail against a live instance. That is
# what put "Error: Service Unavailable" on an admin page while the coordinator was RUNNING.


def test_a_probe_answered_otherwise_says_what_it_got(local_backend, tmp_path):
    port, _ = _tls_backend(tmp_path, lambda _r: _http("503 Service Unavailable"))
    local_backend.PORTS[port] = {"wake_style": "html"}

    assert local_backend._backend_ready(port) is False
    assert local_backend._health_why[port][0] == "answered 503 Service Unavailable"


def test_a_probe_nothing_accepts_says_the_connect_failed(local_backend):
    port = 9  # discard; nothing accepts
    assert local_backend._backend_ready(port) is False
    assert local_backend._health_why[port][0].startswith("connect failed: ")


def test_a_probe_with_no_answer_in_time_says_so(local_backend, tmp_path, monkeypatch):
    import threading as _threading

    port, _ = _tls_backend(tmp_path, lambda _r: (_threading.Event().wait(2), b"")[1])
    monkeypatch.setattr(local_backend, "HEALTH_TIMEOUT", 0.3)

    assert local_backend._backend_ready(port) is False
    assert local_backend._health_why[port][0] == "no answer in 0.3s"


def test_the_503_the_front_door_answers_itself_is_logged_with_its_reason(
    proxy, monkeypatch, caplog
):
    proxy._health_why[443] = ("no answer in 2.5s", 5.1)
    proxy._status_cache = ("RUNNING", 0.0)
    monkeypatch.setattr(proxy, "_https_ready", lambda _port: False)
    monkeypatch.setattr(proxy, "_serve_wake_response", lambda *_a: None)
    monkeypatch.setattr(proxy, "trigger_wake", lambda: None)

    with caplog.at_level("WARNING", logger="front-door"):
        proxy._handle(object(), 443, "10.9.0.4")

    assert caplog.messages == [
        "503 on :443 to 10.9.0.4: /health no answer in 2.5s (5.1s); coordinator RUNNING, "
        "not woken by this proxy"
    ]


def test_a_running_box_whose_probe_missed_once_is_asked_again(local_backend, tmp_path):
    answers = ["503 Service Unavailable", "200 OK"]
    port, requests = _tls_backend(
        tmp_path, lambda _r: _http(answers.pop(0) if answers else "200 OK")
    )
    local_backend.PORTS[port] = {"wake_style": "html"}
    local_backend.set_status("RUNNING")

    assert local_backend._https_ready(port) is True
    assert len(requests) == 2


def test_a_running_box_that_is_really_down_still_gets_the_waking_page(local_backend, tmp_path):
    port, requests = _tls_backend(tmp_path, lambda _r: _http("503 Service Unavailable"))
    local_backend.PORTS[port] = {"wake_style": "html"}
    local_backend.set_status("RUNNING")

    assert local_backend._https_ready(port) is False
    assert len(requests) == 2


def test_a_stopped_box_is_not_probed_twice(local_backend, tmp_path):
    """A second 2.5s connect timeout per connection buys nothing on a box that is not there."""
    port, requests = _tls_backend(tmp_path, lambda _r: _http("503 Service Unavailable"))
    local_backend.PORTS[port] = {"wake_style": "html"}
    local_backend.set_status("TERMINATED")

    assert local_backend._https_ready(port) is False
    assert len(requests) == 1


def test_a_healthy_port_is_answered_from_one_probe(local_backend, tmp_path):
    port, requests = _tls_backend(tmp_path, lambda _r: _http("200 OK"))
    local_backend.PORTS[port] = {"wake_style": "html"}

    assert local_backend._https_ready(port) is True
    assert len(requests) == 1


def test_the_re_probe_replaces_the_cached_no(local_backend, tmp_path):
    """Otherwise the stale NO keeps answering for the rest of the cache window."""
    answers = ["503 Service Unavailable", "200 OK"]
    port, requests = _tls_backend(
        tmp_path, lambda _r: _http(answers.pop(0) if answers else "200 OK")
    )
    local_backend.PORTS[port] = {"wake_style": "html"}
    local_backend.set_status("RUNNING")

    assert local_backend._https_ready(port) is True
    assert local_backend._backend_ready(port) is True
    assert len(requests) == 2


# --- the waking answer speaks the caller's language (REQ-1350) ---------------------------------
# Port 443 carries both document navigations and the SPA's fetch() calls, and wake_style is a
# property of the port, so an XHR was handed the HTML waking page. res.json() fails on it and the
# UI falls back to the bare reason phrase — "Error: Service Unavailable" — instead of saying the
# instance is starting.


@pytest.mark.parametrize(
    "request_bytes",
    [
        b"GET /admin/my-secrets HTTP/1.1\r\nHost: h\r\nSec-Fetch-Dest: document\r\n\r\n",
        b"GET /admin/my-secrets HTTP/1.1\r\nHost: h\r\nAccept: text/html,*/*\r\n\r\n",
    ],
)
def test_a_browser_navigating_is_recognised(proxy, request_bytes):
    assert proxy._wants_html(request_bytes) is True


@pytest.mark.parametrize(
    "request_bytes",
    [
        b"GET /admin/orgs/default/my-secrets HTTP/1.1\r\nHost: h\r\nSec-Fetch-Dest: empty\r\n"
        b"Accept: application/json\r\n\r\n",
        b"POST /data/sql HTTP/1.1\r\nHost: h\r\nAccept: text/html\r\n\r\n",
        b"GET /assets/index.js HTTP/1.1\r\nHost: h\r\nSec-Fetch-Dest: script\r\n\r\n",
        b"",
    ],
)
def test_an_api_call_is_not_mistaken_for_a_navigation(proxy, request_bytes):
    assert proxy._wants_html(request_bytes) is False


def _wake_answer(
    proxy,
    tmp_path,
    monkeypatch,
    request_bytes: bytes,
    trailer: bytes = b"",
) -> tuple[str, bytes]:
    """Serve one real wake response over TLS and return ``(headers, body)`` as the client sees it."""
    import socket as _socket
    import ssl as _ssl
    import threading as _threading

    cert_file, key_file = _self_signed(tmp_path, "front-door")
    monkeypatch.setattr(proxy, "TLS_CERT", str(cert_file))
    monkeypatch.setattr(proxy, "TLS_KEY", str(key_file))

    srv = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        raw, _ = srv.accept()
        proxy._serve_wake_response(raw, 443, "10.9.0.7")

    _threading.Thread(target=serve, daemon=True).start()

    ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = _ssl.CERT_NONE
    with ctx.wrap_socket(_socket.create_connection(("127.0.0.1", port), timeout=5)) as tls:
        tls.settimeout(5)
        tls.sendall(request_bytes)
        if trailer:
            # A separate write, so the server's first recv sees the headers alone — the shape a
            # real POST arrives in.
            tls.sendall(trailer)
        received = b""
        while True:
            chunk = tls.recv(65536)
            if not chunk:
                break
            received += chunk
    srv.close()
    head, _, body = received.partition(b"\r\n\r\n")
    return head.decode("latin-1"), body


def test_a_navigation_to_a_waking_instance_gets_the_waking_page(proxy, tmp_path, monkeypatch):
    monkeypatch.setattr(proxy, "waking_from_idle", lambda: True)  # this proxy woke it
    head, body = _wake_answer(
        proxy,
        tmp_path,
        monkeypatch,
        b"GET / HTTP/1.1\r\nHost: h\r\nSec-Fetch-Dest: document\r\n\r\n",
    )

    assert head.startswith("HTTP/1.1 503 Service Unavailable")
    assert "text/html" in head
    assert b"Waking your instance" in body


def test_an_xhr_to_a_waking_instance_gets_a_translatable_json_error(proxy, tmp_path, monkeypatch):
    monkeypatch.setattr(proxy, "waking_from_idle", lambda: True)  # this proxy woke it
    head, body = _wake_answer(
        proxy,
        tmp_path,
        monkeypatch,
        b"GET /admin/orgs/default/my-secrets HTTP/1.1\r\nHost: h\r\nSec-Fetch-Dest: empty\r\n\r\n",
    )

    assert head.startswith("HTTP/1.1 503 Service Unavailable")
    assert "application/json" in head
    assert "Retry-After: 120" in head
    payload = json.loads(body)
    # REQ-1350: the UI translates `code` and falls back to the English `detail`. Neither may be
    # missing, or the SPA is back to rendering res.statusText.
    assert payload["code"] == "front_door.coordinator_waking"
    assert payload["detail"]
    assert payload["retry_after_seconds"] == 120


def test_a_graphql_post_to_a_waking_instance_gets_the_json_error(proxy, tmp_path, monkeypatch):
    """GraphQL is a POST whose body lands in a segment after the headers."""
    monkeypatch.setattr(proxy, "waking_from_idle", lambda: True)  # this proxy woke it
    payload = b'{"query":"{ tables { id } }"}'
    head, body = _wake_answer(
        proxy,
        tmp_path,
        monkeypatch,
        b"POST /graphql HTTP/1.1\r\nHost: h\r\nSec-Fetch-Dest: empty\r\n"
        b"Content-Type: application/json\r\n" + f"Content-Length: {len(payload)}\r\n\r\n".encode(),
        trailer=payload,
    )

    assert head.startswith("HTTP/1.1 503 Service Unavailable")
    assert json.loads(body)["code"] == "front_door.coordinator_waking"


def _tls_pair(tmp_path, monkeypatch, proxy):
    """A connected TLS client/server socket pair on localhost, returned as ``(client, server)``."""
    import socket as _socket
    import ssl as _ssl
    import threading as _threading

    cert_file, key_file = _self_signed(tmp_path, "pair")
    srv = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    server_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(str(cert_file), str(key_file))
    accepted: list = []

    def accept():
        raw, _ = srv.accept()
        accepted.append(server_ctx.wrap_socket(raw, server_side=True))

    thread = _threading.Thread(target=accept, daemon=True)
    thread.start()
    client_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = _ssl.CERT_NONE
    client = client_ctx.wrap_socket(_socket.create_connection(("127.0.0.1", port), timeout=5))
    thread.join(5)
    srv.close()
    return client, accepted[0]


def test_the_rest_of_a_request_is_read_before_the_close(proxy, tmp_path, monkeypatch):
    """Unread bytes in the receive buffer make the close an RST rather than a FIN, and the browser
    reports a transport failure instead of the 503 just written -- which is what put "Could not
    load registered tables: Failed to fetch" on the tables page while the coordinator was up."""
    client, server = _tls_pair(tmp_path, monkeypatch, proxy)
    client.sendall(b'{"query":"{ tables { id } }"}')

    proxy._drain(server)

    server.settimeout(0.2)
    with pytest.raises((TimeoutError, OSError)):
        server.recv(65536)  # nothing left: the body was consumed
    client.close()
    server.close()


def test_draining_a_request_with_nothing_left_does_not_hang_the_answer(
    proxy, tmp_path, monkeypatch
):
    """The common case is a GET whose bytes were all taken by the first recv."""
    client, server = _tls_pair(tmp_path, monkeypatch, proxy)
    started = time.monotonic()

    proxy._drain(server)

    assert time.monotonic() - started < proxy.DRAIN_TIMEOUT * 4
    client.close()
    server.close()


def _routing(proxy, monkeypatch, ready: bool):
    """Drive ``_handle`` on the browser port with the readiness answer fixed, recording the route."""
    took: list[str] = []
    monkeypatch.setattr(proxy, "_https_ready", lambda _port: ready)
    monkeypatch.setattr(proxy, "_backend_connect", lambda port, timeout=None: object())
    monkeypatch.setattr(proxy, "_splice", lambda *_a: took.append("spliced"))
    monkeypatch.setattr(proxy, "_serve_wake_response", lambda *_a: took.append("wake_page"))
    monkeypatch.setattr(proxy, "trigger_wake", lambda: took.append("wake_call"))
    proxy._handle(object(), 443, "10.9.0.4")
    return took


def test_an_unready_backend_gets_the_waking_page_not_the_broken_site(proxy, monkeypatch):
    # The page, and no wake: only the page's own script asks for one (_serve_wake_response).
    assert _routing(proxy, monkeypatch, ready=False) == ["wake_page"]


def test_a_ready_backend_is_spliced_straight_through(proxy, monkeypatch):
    assert _routing(proxy, monkeypatch, ready=True) == ["spliced"]


def test_a_quiet_connection_outlasts_the_ui_servers_own_proxy_timeout(proxy):
    """The splice drops a connection quiet for SPLICE_IDLE_SECONDS. It cut a demo sandbox's open
    at 300 s, before the UI server's own proxy timeout (ui.proxy_timeout) gave the app its answer:
    the front door must never be the shorter of the two."""
    from provisa.core.settings_registry import setting

    assert proxy.SPLICE_IDLE_SECONDS > setting("ui.proxy_timeout").default


def _request(path: str, accept: str = "text/html") -> bytes:
    return f"GET {path} HTTP/1.1\r\nHost: cloud.provisa.dev\r\nAccept: {accept}\r\n\r\n".encode()


@pytest.mark.parametrize(
    "path",
    ["/demos", "/demos/retail", "/demos/retail?x=1", "/public/demos/retail/status", "/sandboxes/x"],
)
def test_a_request_for_a_demo_is_known_as_one(proxy, path):
    assert proxy._names_a_demo(_request(path))


@pytest.mark.parametrize("path", ["/", "/data/graphql", "/demosx", "/admin/demos"])
def test_any_other_request_is_not(proxy, path):
    assert not proxy._names_a_demo(_request(path))


def test_a_demo_request_starts_the_sandbox_vm_beside_the_coordinator(proxy):
    """REQ-2006: the VM was started only once the coordinator was up, and a visitor waited for the
    two one after the other. A wake for a demo starts it at once, and only once."""
    proxy.set_status("TERMINATED")
    proxy._last_sandbox_call = float("-inf")
    proxy.start_sandbox()
    assert ("POST", "instances/sandbox/start") in proxy.calls
    proxy.calls.clear()
    proxy.wake_sandbox(wait=True)
    proxy.wake_sandbox(wait=True)
    assert proxy.calls.count(("POST", "instances/sandbox/start")) == 1


def test_a_suspended_sandbox_vm_is_resumed(proxy):
    """The sandbox VM suspends itself when idle (provisa.scheduler.jobs.stop_idle_sandbox_vm), and
    the Compute API refuses to start a suspended instance."""
    proxy.set_status("SUSPENDED")
    proxy.start_sandbox()
    assert ("POST", "instances/sandbox/resume") in proxy.calls
    assert ("POST", "instances/sandbox/start") not in proxy.calls


def test_a_sandbox_vm_already_up_is_not_started_again(proxy):
    proxy.set_status("RUNNING")
    proxy.start_sandbox()
    assert not [c for c in proxy.calls if c[0] == "POST"]


def test_a_deployment_with_no_sandbox_vm_starts_none(proxy, monkeypatch):
    monkeypatch.setattr(proxy, "SANDBOX_INSTANCE", "")
    proxy._last_sandbox_call = float("-inf")
    proxy.wake_sandbox(wait=True)
    assert proxy.calls == []


def test_the_waking_page_says_the_real_wait_and_how_far_along_it_is(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 1000.0)
    proxy._last_woke = 1000.0 - 75
    page = proxy.waking_page(proxy.WAKING_TEXT)
    assert "about five minutes" in page
    assert "two minutes" not in page
    assert "1:15" in page
    assert "width:25%" in page


def test_the_waking_answer_to_a_fetch_says_the_real_wait(proxy):
    assert "about five minutes" in proxy.waking_json(True)["detail"]
    assert proxy.waking_json(True)["code"] == "front_door.coordinator_waking"
    assert proxy.waking_json(False)["code"] == "front_door.coordinator_updating"


def test_the_updating_page_claims_no_progress(proxy):
    assert "__PROGRESS__" not in proxy.waking_page(proxy.UPDATING_TEXT)
    assert "wake-bar" not in proxy.waking_page(proxy.UPDATING_TEXT).split("</style>", 1)[1]


# --- the public deployment (maintainer 2026-12-19) --------------------------------------------
#
# cloud.provisa.dev and its demos are for the public: terraform feeds activity_cidrs from
# var.public_cidrs, whose default is everyone, so a visitor from any address wakes a sleeping
# coordinator and waits, as the admin's address did when it was the only one admitted.


def _public_default() -> list[str]:
    variables = (REPO / "terraform/gcp-saas/variables.tf").read_text()
    body = variables[variables.index('variable "public_cidrs"') :]
    body = body[: body.index("\n}\n")]
    found = re.search(r"default\s*=\s*\[(.*?)\]", body, re.DOTALL)
    assert found is not None
    return re.findall(r'"([^"]+)"', found.group(1))


@pytest.fixture
def public_proxy(tmp_path, monkeypatch):
    return _load_proxy(tmp_path, monkeypatch, {**CONFIG, "activity_cidrs": _public_default()})


@pytest.mark.parametrize("peer", ["45.33.32.156", "203.0.113.9", "10.9.0.4"])
def test_any_visitor_gets_the_page_that_wakes_the_public_coordinator(
    public_proxy, monkeypatch, peer
):
    """Any address may wake the public coordinator, from the waking page (2026-12-21: a hit by
    itself no longer does, see the human-wake section)."""
    woke: list[bool] = []
    answered: list[int] = []
    monkeypatch.setattr(public_proxy, "trigger_wake", lambda: woke.append(True))
    monkeypatch.setattr(public_proxy, "_https_ready", lambda p: False)
    monkeypatch.setattr(
        public_proxy, "_serve_wake_response", lambda c, p, _peer: answered.append(p)
    )

    public_proxy._handle(_FakeClient(), 443, peer)

    assert woke == []
    assert answered == [443]
    assert public_proxy.counts_as_activity(peer) is True


def test_a_burst_of_public_visitors_still_makes_one_start_call(public_proxy, monkeypatch):
    """The debounce that bounded the admin's wakes bounds the public's: one start per window."""
    public_proxy.set_status("SUSPENDED")
    _clock(monkeypatch, public_proxy, 50_000.0)
    for _ in range(20):
        public_proxy.trigger_wake()
    assert public_proxy.calls.count(("POST", "instances/coordinator/resume")) == 1


# --- only a visitor's page wakes it (2026-12-21) ----------------------------------------------
#
# Internet scanners probing :443 and :8000 woke the public coordinator 69 times in a day and used
# up the cost guard's daily hours, after which every real wake was suspended within minutes. A hit
# on a sleeping coordinator now gets the waking page and wakes nothing; the page's own script asks
# for the wake, a same-origin POST to WAKE_PATH, so a client that does not run the page wakes
# nothing. Protocol ports that cannot show a page refuse, and say how to wake it.

HOST = "cloud.provisa.test"


def _wake_post(origin: str | None, path: str = "/") -> bytes:
    from urllib.parse import quote

    lines = [
        f"POST /__front-door/wake?for={quote(path, safe='')} HTTP/1.1",
        f"Host: {HOST}",
        "Content-Length: 0",
    ]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


@pytest.fixture
def woken(proxy, monkeypatch):
    """The wakes asked for, coordinator and sandbox, with the coordinator asleep."""
    calls: list[str] = []
    monkeypatch.setattr(proxy, "trigger_wake", lambda: calls.append("coordinator"))
    monkeypatch.setattr(proxy, "wake_sandbox", lambda wait=False: calls.append("sandbox"))
    proxy.set_status("SUSPENDED")
    return calls


def test_a_probe_on_the_browser_port_wakes_nothing(proxy, tmp_path, monkeypatch, woken):
    head, body = _wake_answer(
        proxy,
        tmp_path,
        monkeypatch,
        f"GET / HTTP/1.1\r\nHost: {HOST}\r\nAccept: text/html\r\n\r\n".encode(),
    )

    assert head.startswith("HTTP/1.1 503 Service Unavailable")
    assert woken == []
    # The page a person sees says it is waking, and carries the script that asks for the wake.
    assert b"Waking your instance" in body
    assert proxy.WAKE_PATH.encode() in body


def test_a_probe_of_a_demo_path_starts_no_sandbox_vm(proxy, tmp_path, monkeypatch, woken):
    _wake_answer(proxy, tmp_path, monkeypatch, _request("/demos/retail"))

    assert woken == []


def test_an_api_probe_wakes_nothing(proxy, tmp_path, monkeypatch, woken):
    head, body = _wake_answer(
        proxy,
        tmp_path,
        monkeypatch,
        f"GET /health HTTP/1.1\r\nHost: {HOST}:8000\r\nAccept: */*\r\n\r\n".encode(),
    )

    assert head.startswith("HTTP/1.1 503 Service Unavailable")
    assert json.loads(body)["code"] == "front_door.coordinator_waking"
    assert woken == []


def test_the_pages_wake_post_wakes_the_coordinator(proxy, tmp_path, monkeypatch, woken):
    head, body = _wake_answer(proxy, tmp_path, monkeypatch, _wake_post(f"https://{HOST}"))

    assert head.startswith("HTTP/1.1 202 Accepted")
    assert woken == ["coordinator"]


def test_the_wake_post_from_a_demo_page_starts_the_sandbox_vm_too(
    proxy, tmp_path, monkeypatch, woken
):
    _wake_answer(proxy, tmp_path, monkeypatch, _wake_post(f"https://{HOST}", "/demos/retail"))

    assert sorted(woken) == ["coordinator", "sandbox"]


@pytest.mark.parametrize(
    "origin", ["https://evil.example", f"http://{HOST}", f"https://{HOST}.evil.example", None]
)
def test_a_wake_post_from_another_origin_wakes_nothing(proxy, tmp_path, monkeypatch, woken, origin):
    head, _body = _wake_answer(proxy, tmp_path, monkeypatch, _wake_post(origin))

    assert head.startswith("HTTP/1.1 403 Forbidden")
    assert woken == []


def test_the_wake_post_is_refused_on_the_api_port(proxy, tmp_path, monkeypatch, woken):
    """Only the browser port serves the page whose script asks for the wake."""
    monkeypatch.setitem(proxy.PORTS, 443, {"wake_style": "json"})

    _wake_answer(proxy, tmp_path, monkeypatch, _wake_post(f"https://{HOST}"))

    assert woken == []


@pytest.mark.parametrize("port", [443, 5432])
def test_a_probe_on_any_port_of_a_sleeping_coordinator_wakes_nothing(
    proxy, monkeypatch, woken, port
):
    monkeypatch.setattr(proxy, "_https_ready", lambda p: False)
    monkeypatch.setattr(proxy, "_backend_connect", lambda p, timeout=None: None)
    monkeypatch.setattr(proxy, "_serve_wake_response", lambda c, p, _peer: None)
    monkeypatch.setattr(proxy, "_refuse_raw", lambda c, p: None)
    monkeypatch.setattr(proxy.time, "sleep", lambda s: None)

    proxy._handle(_FakeClient(), port, "10.9.0.4")

    assert woken == []


def _pgwire_refusal(proxy, monkeypatch, first: bytes) -> bytes:
    """Drive a pgwire client into the raw port of a sleeping coordinator; return what it got."""
    import socket as _socket
    import struct
    import threading as _threading

    monkeypatch.setattr(proxy, "_backend_connect", lambda p, timeout=None: None)
    ours, theirs = _socket.socketpair()
    handler = _threading.Thread(target=proxy._handle, args=(theirs, 5432, "10.9.0.4"))
    handler.start()
    ours.settimeout(5)
    got = b""
    ours.sendall(first)
    if first == struct.pack("!ii", 8, 80877103):  # SSLRequest: refused, then the startup
        got += ours.recv(1)
        params = b"user\x00alice\x00\x00"
        ours.sendall(struct.pack("!ii", 8 + len(params), 196608) + params)
    while True:
        chunk = ours.recv(65536)
        if not chunk:
            break
        got += chunk
    handler.join(5)
    ours.close()
    return got


@pytest.mark.parametrize("ssl_first", [True, False])
def test_a_pgwire_client_is_told_how_to_wake_a_sleeping_coordinator(
    proxy, monkeypatch, woken, ssl_first
):
    import struct

    params = b"user\x00alice\x00\x00"
    first = (
        struct.pack("!ii", 8, 80877103)
        if ssl_first
        else struct.pack("!ii", 8 + len(params), 196608) + params
    )

    got = _pgwire_refusal(proxy, monkeypatch, first)

    if ssl_first:
        assert got[:1] == b"N"
        got = got[1:]
    assert got[:1] == b"E"
    assert b"57P03" in got
    assert b"browser" in got
    assert woken == []


def test_a_protocol_the_front_door_cannot_speak_is_closed_and_logged(
    proxy, monkeypatch, woken, caplog
):
    """Bolt, Flight and gRPC cannot carry a message without their own framing: the client is
    closed, and the journal says why."""
    import socket as _socket
    import threading as _threading

    monkeypatch.setattr(proxy, "_backend_connect", lambda p, timeout=None: None)
    ours, theirs = _socket.socketpair()
    with caplog.at_level("INFO", logger="front-door"):
        handler = _threading.Thread(target=proxy._handle, args=(theirs, 5432, "10.9.0.4"))
        handler.start()
        ours.sendall(b"\x60\x60\xb0\x17" + b"\x00" * 16)  # Bolt's handshake
        ours.settimeout(5)
        assert ours.recv(65536) == b""
        handler.join(5)
    ours.close()

    assert woken == []
    assert any("asleep" in m and ":5432" in m for m in caplog.messages)


def test_a_sleeping_coordinators_page_says_it_is_waking_before_the_wake(proxy, monkeypatch):
    """Before the page's POST lands nothing has woken it, yet it is not being updated either."""
    proxy.set_status("SUSPENDED")
    assert proxy.waking_from_idle() is False

    assert proxy.wake_text_applies() is True


def test_a_running_coordinator_that_is_not_serving_is_being_updated(proxy):
    proxy.set_status("RUNNING")

    assert proxy.wake_text_applies() is False


def test_the_waking_page_posts_the_wake_from_its_own_origin(proxy):
    html = proxy.waking_page(proxy.WAKING_TEXT)
    assert f'fetch("{proxy.WAKE_PATH}?for="' in html
    assert 'method:"POST"' in html
    # Relative, so the browser sends its own Origin: the front door checks it against the Host.
    assert "http://" not in html and "https://" not in html


# --- what keeps it awake, and what a visitor is told past the day's hours (REQ-2006) ------------


def test_a_scanners_probe_does_not_keep_the_coordinator_awake(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy._last_activity = 1.0

    proxy._splice(_dead_pair(), _dead_pair(), True, "10.9.0.7")
    assert not proxy.note_traffic("10.9.0.7", 400)

    assert proxy._last_activity == 1.0


def test_an_address_that_ran_the_page_or_moved_real_traffic_does(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy.note_traffic("10.9.0.8", 0, ran_page=True)
    proxy.note_traffic("10.9.0.9", proxy.VISITOR_BYTES)

    for peer in ("10.9.0.8", "10.9.0.9"):
        proxy._last_activity = 1.0
        proxy._splice(_dead_pair(), _dead_pair(), True, peer)
        assert proxy._last_activity == 100_000.0


def test_an_address_is_a_visitor_for_its_window_only(proxy, monkeypatch):
    _clock(monkeypatch, proxy, 100_000.0)
    proxy.note_traffic("10.9.0.9", proxy.VISITOR_BYTES)
    _clock(monkeypatch, proxy, 100_000.0 + proxy.VISITOR_WINDOW_SECONDS + 1)

    assert not proxy.note_traffic("10.9.0.9", 0)


def _hours(proxy, **ran):
    """The guard's counted hours: each machine ran that many, ending now."""
    now = time.time()
    proxy.GUARD_STATE_PATH.write_text(
        json.dumps({name: [[now - hours * 3600, now]] for name, hours in ran.items()})
    )


def _post_wake(proxy, page="/"):
    host = "cloud.example"
    return proxy._wake_request(
        443,
        f"POST {proxy.WAKE_PATH}?for={page} HTTP/1.1\r\nHost: {host}\r\n"
        f"Origin: https://{host}\r\n\r\n".encode(),
        "10.9.0.7",
    )


def test_past_the_days_hours_a_visitor_is_told_and_nothing_is_woken(proxy):
    proxy.set_status("SUSPENDED")
    _hours(proxy, coordinator=8)

    code, answer = _post_wake(proxy)

    assert code == "503 Service Unavailable"
    assert answer["code"] == "front_door.coordinator_out_of_hours"
    assert not [c for c in proxy.calls if c[0] == "POST"]
    opens = datetime.datetime.fromisoformat(answer["params"]["opens_at"])
    hours = (opens.timestamp() - time.time()) / 3600
    # It ran the last 8 hours: half an hour of them is more than a day old 16.5 hours from now.
    assert 16.3 < hours < 16.7


def test_inside_the_days_hours_the_page_wakes_it(proxy):
    proxy.set_status("SUSPENDED")
    _hours(proxy, coordinator=7)

    assert _post_wake(proxy) == ("202 Accepted", {"status": "waking"})
    assert ("POST", "instances/coordinator/resume") in proxy.calls


def test_a_demos_page_also_needs_the_sandbox_vms_hours(proxy):
    proxy.set_status("SUSPENDED")
    _hours(proxy, coordinator=1, sandbox=6)

    assert _post_wake(proxy, "/demos/x")[0] == "503 Service Unavailable"
    assert _post_wake(proxy)[0] == "202 Accepted"


# --- a suspend that is accepted and not done ----------------------------------------------------


def _ticking(proxy, monkeypatch):
    clock = {"at": 100_000.0}
    own = {
        **vars(proxy.time),
        "monotonic": lambda: clock["at"],
        "sleep": lambda s: clock.update(at=clock["at"] + s),
    }
    monkeypatch.setattr(proxy, "time", SimpleNamespace(**own))
    proxy._last_activity = clock["at"] - proxy.IDLE_STOP_SECONDS - 1
    proxy._last_start_call = 0.0
    proxy._active_conns = 0


def _posts(proxy):
    return [path for method, path in proxy.calls if method == "POST"]


def test_a_coordinator_that_does_not_suspend_is_stopped(proxy, monkeypatch):
    _ticking(proxy, monkeypatch)
    proxy.set_obeys(False)

    proxy.reap_idle()

    assert _posts(proxy) == ["instances/coordinator/suspend", "instances/coordinator/stop"]


def test_one_that_a_visitor_came_back_to_meanwhile_is_left(proxy, monkeypatch):
    _ticking(proxy, monkeypatch)
    monkeypatch.setattr(proxy, "went_down", lambda: proxy._touch())

    proxy.reap_idle()

    assert _posts(proxy) == ["instances/coordinator/suspend"]
