# Copyright (c) 2026 Kenneth Stott
# Canary: 569e177d-4d8e-46f7-a269-a776b1e73a6d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``provisa`` console entry point (REQ-1128).

Launches the pip-installed embedded tier (REQ-1126): a self-contained Provisa
system — embedded PostgreSQL control plane + embedded DuckDB engine + in-memory cache — with
no Docker, Node, or external services. ``provisa run`` starts the API app and the
UI static/proxy server together in a single process and serves the precompiled
React UI packaged into the wheel (REQ-1127).

Full multi-engine federation stays available by pointing at a customer-provided
external engine (REQ-1129): set ``TRINO_HOST``/``TRINO_PORT`` (or the
``federation_engine_host``/``federation_engine_port`` config) before launch and
the embedded DuckDB default is replaced by the external coordinator.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import platform
import sys
from pathlib import Path

from provisa.api.admin.secret_redaction import redact_url_password  # REQ-1575

_DEFAULT_DATA_DIR = Path.home() / ".provisa" / "native"
_PKG_ROOT = Path(__file__).resolve().parent  # the installed ``provisa`` package
_REPO_ROOT = Path(__file__).resolve().parents[1]  # repo root when running from source


def _resolve_demo() -> tuple[Path, Path]:
    """Return (demo_config, demo_data_dir): the bundled demo — the pre-federated ``provisa-install``
    config (pet-store + shelter sample domains over embedded SQLite) plus its sample-data directory.

    Prefers the wheel-staged copy under ``provisa/_config`` (REQ-1127); falls back to the repo tree
    when running from a source checkout.
    """
    pkg_cfg = _PKG_ROOT / "_config" / "provisa-install.yaml"
    if pkg_cfg.exists():
        return pkg_cfg, _PKG_ROOT / "_config" / "demo" / "files"
    return _REPO_ROOT / "config" / "provisa-install.yaml", _REPO_ROOT / "demo" / "files"


def _resolve_base_config() -> Path:
    """Return the shipped minimal install skeleton (``provisa-install-base.yaml``): system sources +
    domains, the built-in ``admin`` role, empty tables, ``auth: none``. ``ProvisaConfig`` requires
    ``sources``/``domains``/``tables``/``roles``, so a fileless first-run install has no valid config
    for ``_load_and_build`` to parse; the setup wizard layers ``auth`` onto this base to produce one.

    Prefers the wheel-staged copy under ``provisa/_config`` (REQ-1127); falls back to the repo tree.
    """
    pkg_cfg = _PKG_ROOT / "_config" / "provisa-install-base.yaml"
    if pkg_cfg.exists():
        return pkg_cfg
    return _REPO_ROOT / "config" / "provisa-install-base.yaml"


def _apply_demo_config() -> Path:
    """Point the embedded runtime at the bundled demo (REQ-414 sample federation). Sets PROVISA_CONFIG
    to the demo config and PROVISA_DEMO_DIR to its sample-data dir (the config resolves the embedded
    SQLite paths through ``${env:PROVISA_DEMO_DIR}``). ``setdefault`` so an explicit override wins.
    Unreachable optional demo sources (the openapi/graphql mocks) are best-effort and never abort
    startup (app_loaders), so the demo runs fully offline on the two embedded SQLite sources."""
    cfg, data_dir = _resolve_demo()
    if not cfg.exists():
        raise FileNotFoundError(f"demo config not found (looked for {cfg})")
    os.environ.setdefault("PROVISA_CONFIG", str(cfg))
    os.environ.setdefault("PROVISA_DEMO", "1")
    os.environ.setdefault("PROVISA_DEMO_DIR", str(data_dir))
    return cfg


def _install_config_path() -> Path:
    """The install's own config: ``provisa.yaml`` in PROVISA_HOME, the same location and rule as
    scripts/provisa (``~/.provisa_home`` names the home, else ``~/.provisa``)."""
    pointer = Path.home() / ".provisa_home"
    home = Path(pointer.read_text().strip()) if pointer.is_file() else Path.home() / ".provisa"
    return home / "provisa.yaml"


def _apply_install_config() -> Path:
    """Name the non-demo install's config (REQ-528: the app has no default config path). The file
    is absent on the first start, where the setup wizard writes it (REQ-164). An operator-set
    PROVISA_CONFIG wins."""
    os.environ.setdefault("PROVISA_CONFIG", str(_install_config_path()))
    return Path(os.environ["PROVISA_CONFIG"])


def _config_names_engine() -> bool:
    """Whether the config file this process loads names a federation engine (REQ-2269).

    No ``PROVISA_CONFIG``, or a path with no file yet (the fileless first run the setup wizard
    writes, REQ-164), is a config that names nothing: both are designed launch states, not errors.
    A file that exists is parsed strictly, so a broken config fails here rather than being read as
    silent.
    """
    import yaml

    value = os.environ.get("PROVISA_CONFIG")
    if not value:
        return False
    path = Path(value).expanduser()
    if not path.exists():
        return False
    return bool((yaml.safe_load(path.read_text()) or {}).get("federation_engine"))


# The profile's engine and the materialize store that engine reads: applied together or not at all.
_PROFILE_ENGINE_KEYS = frozenset({"PROVISA_ENGINE", "PROVISA_MATERIALIZE_URL"})


def _apply_embedded_env(data_dir: Path) -> list[str]:
    """Resolve and apply the embedded ("native") launch environment (REQ-1126, REQ-1129).

    Reuses the tested capabilities-preset resolver (desktop_profile.load_profile) so the
    embedded tier is the exact same self-contained runtime the desktop installer ships:
    DuckDB engine, embedded PostgreSQL control plane (REQ-1535), fakeredis cache. Existing process env wins
    (setdefault) so a customer-provided external engine (TRINO_HOST/PORT, PROVISA_ENGINE_URL)
    layered on before launch is preserved.

    The profile's engine is a default (REQ-2269): it is applied only when neither the environment
    nor the config file names an engine, so a config's ``federation_engine`` wins over it. The
    profile's materialize store belongs to the profile's engine and is applied only with it: under
    a config-named engine the store is that engine's own declared default (Trino's is the
    control-plane PostgreSQL), unless the environment names one.

    The control plane (REQ-2269, amended 2026-11-26): with PLATFORM_DATABASE_URL and
    TENANT_DATABASE_URL both set (a host install's own PostgreSQL), it is that server and no
    embedded one starts; one without the other is refused.
    """
    from provisa.core.desktop_profile import load_profile

    url_keys = ("PLATFORM_DATABASE_URL", "TENANT_DATABASE_URL")
    named = [key for key in url_keys if os.environ.get(key)]
    if len(named) == 1:
        (missing,) = set(url_keys) - set(named)
        raise SystemExit(
            f"{named[0]} is set but {missing} is not: set both to run on that PostgreSQL, "
            "or neither for the embedded control plane"
        )
    control_plane = "postgresql" if named else None
    profile = load_profile("native", data_dir=data_dir, control_plane=control_plane)
    config_engine = _config_names_engine()
    for key, value in profile.env.items():
        if key in _PROFILE_ENGINE_KEYS and config_engine:
            continue
        os.environ.setdefault(key, value)
    notes = list(profile.notes)

    # REQ-294: a pip install stages its extensions and connector bundles here, on first launch, from
    # the machine's configured package index; a directory already filled is used without fetching.
    # An install whose environment names its directories staged them already, or its launch did.
    if not os.environ.get("PROVISA_DUCKDB_EXT_DIR"):
        from provisa.runtime_deps.stage_assets import BUNDLES_DIR, DUCKDB_DIR, main as stage_assets

        if stage_assets([str(data_dir)]) != 0:
            raise SystemExit("Provisa's DuckDB extensions and connector bundles did not stage")
        os.environ["PROVISA_DUCKDB_EXT_DIR"] = str(data_dir / DUCKDB_DIR)
        os.environ.setdefault("PROVISA_RUNTIME_DEPS_CACHE", str(data_dir / BUNDLES_DIR))
        notes.append(f"duckdb extensions and connector bundles: staged under {data_dir}")
    return notes


def _control_plane_drift() -> str | None:
    """Return a ``plane:table.column`` description of the FIRST schema drift in the embedded control
    plane, else None.

    V1 has no migrations (``create_all`` never ALTERs an existing table), so a native DB left by an
    OLDER Provisa whose table is missing a column the current ORM writes crashes startup with e.g.
    ``no such column: load_protected`` — and uvicorn swallows that inside its lifespan, so the app
    just dies with no useful message. This detects it BEFORE serving so ``run`` can fail loud with a
    ``--reset`` hint. Only MISSING columns are drift; extra DB columns (newer DB on older code) are
    not this failure mode and are ignored.

    Read AFTER the launch environment is applied (REQ-1535): the embedded plane is a PostgreSQL
    instance whose socket the profile resolver starts and names, so the URL is the only way to
    reach it — there is no file to stat. Both planes are that one instance, and each is inspected
    under its own metadata because they own different tables in it.
    """
    import sqlalchemy as sa

    from provisa.core import schema_admin, schema_org
    from provisa.core.database import create_engine_from_url

    # The registry's tables are brought up to date by the start itself (init_registry_schema adds
    # the columns they lack), so a column missing there is no reason to stop.
    completed_on_start = {t.name for t in schema_admin.REGISTRY_TABLES}
    for plane, meta, skipped in (
        ("platform", schema_admin.metadata, completed_on_start),
        ("tenant", schema_org.metadata, set()),
    ):
        engine = create_engine_from_url(os.environ[f"{plane.upper()}_DATABASE_URL"])
        try:
            with engine.connect() as conn:
                insp = sa.inspect(conn)
                present = set(insp.get_table_names())
                for table in meta.tables.values():
                    if table.name not in present or table.name in skipped:
                        continue  # a table the start creates or completes — not drift
                    have = {c["name"] for c in insp.get_columns(table.name)}
                    for col in table.columns:
                        if col.name not in have:
                            return f"{plane}:{table.name}.{col.name}"
        finally:
            engine.dispose()
    return None


def _reset_control_plane(data_dir: Path) -> list[str]:
    """Drop the embedded control-plane database so the next start rebuilds it at the current schema.

    REQ-1535 makes that plane a bundled PostgreSQL, so a pristine start is a dropped database rather
    than deleted files — the data directory is the SERVER's and holds the cluster the next start
    boots. The demo re-seeds from config; a non-demo install re-registers from config/UI. Returns
    what was dropped, empty when the install has never been started.
    """
    from provisa.core.control_plane_pg import reset

    pg_dir = data_dir / "control-pg"
    if not pg_dir.exists():
        return []
    reset(str(pg_dir))
    return ["database provisa"]


async def _announce_ready(
    host: str, api_port: int, ui_port: int, *, demo: bool, open_browser: bool
) -> None:
    """Wait for the API to be genuinely warm (/ready 200 — the boot warmup probe has attached the
    store and warmed the engine), then print a completion line and open the browser. /ready (not
    /health) is the gate so the browser opens onto a warm app whose first query is not cold.

    Best-effort and non-fatal: any failure here must never take down the servers (they run in the
    same gather), and a timeout still tells the user how to open it manually. ``?tour=1`` auto-starts
    the guided tour for a demo run (App.tsx reads the query param)."""
    import httpx

    ready_url = f"http://{host}:{api_port}/ready"
    url = f"http://{host}:{ui_port}/?tour=1" if demo else f"http://{host}:{ui_port}/"
    deadline = 300  # seconds; the servers keep running past this — we just stop polling
    waited = 0.0
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            while waited < deadline:
                try:
                    if (await client.get(ready_url)).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass  # not up yet / still warming (503) — keep polling
                await asyncio.sleep(0.5)
                waited += 0.5
            else:
                print(
                    f"\nProvisa is still starting — open {redact_url_password(url)} in your browser.",
                    flush=True,
                )
                return

        print(f"\n✓ Provisa is ready — {redact_url_password(url)}", flush=True)
        if open_browser:
            import webbrowser

            try:
                opened = webbrowser.open(url)
            except Exception:
                opened = False
            if not opened:
                print(
                    f"  Open {redact_url_password(url)} in your browser to get started.", flush=True
                )
    except Exception as exc:  # never let the announcer crash the servers
        print(
            f"\nProvisa is running — open {redact_url_password(url)} in your browser (announce: {exc}).",
            flush=True,
        )


# uvicorn's 5s default expires an idle connection while the browser still holds it pooled, and the
# cloud front door splices client to backend one-to-one, so that close tears down the browser's
# connection too. The browser only finds out when it writes the next request into the dead socket,
# and it does not retry a POST — which is how filling in a form for more than five seconds ended in
# "Failed to fetch". This sits above the front door's 300s splice idle timeout so the proxy, not
# uvicorn, is what closes first.
KEEP_ALIVE_SECONDS = 620


_WILDCARD_BINDS = frozenset({"0.0.0.0", "::", ""})  # nosec B104 - compared, never bound


def _name_local_address(host: str, api_port: int) -> None:
    """REQ-2135: a local start names the address its API listens on; the boot stores it as
    server.public_url when that is unset (provisa/core/local_install.py)."""
    from provisa.core.local_install import LOCAL_ADDRESS_ENV

    # A wildcard bind (every address) is no address a client names; on this host the server it
    # starts is reached as localhost (release 513's installed host stored http://0.0.0.0:8000).
    address = "localhost" if host in _WILDCARD_BINDS else host
    os.environ.setdefault(LOCAL_ADDRESS_ENV, f"http://{address}:{api_port}")


async def _serve(host: str, api_port: int, ui_port: int, *, demo: bool, open_browser: bool) -> None:
    import uvicorn

    from provisa.api.app import create_app

    # ui_server reads PROVISA_API_URL at import time to build its reverse-proxy target,
    # so it must be set before the module is imported.
    os.environ.setdefault("PROVISA_API_URL", f"http://127.0.0.1:{api_port}")
    _name_local_address(host, api_port)
    from provisa import ui_server

    api = uvicorn.Server(
        uvicorn.Config(
            create_app,
            factory=True,
            host=host,
            port=api_port,
            log_level="info",
            timeout_keep_alive=KEEP_ALIVE_SECONDS,
        )
    )
    ui = uvicorn.Server(
        uvicorn.Config(
            ui_server.app,
            host=host,
            port=ui_port,
            # The api server above configured the uvicorn loggers; this one must not reset them.
            log_config=None,
            log_level=None,
            timeout_keep_alive=KEEP_ALIVE_SECONDS,
        )
    )
    await asyncio.gather(
        api.serve(),
        ui.serve(),
        _announce_ready(host, api_port, ui_port, demo=demo, open_browser=open_browser),
    )


def _wants_json(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False))


def _cmd_license_apply(args: argparse.Namespace) -> int:
    """`provisa license apply <file>` — verify + install a license offline (REQ-1139)."""
    from provisa.licensing import apply_license

    result = apply_license(Path(args.file).expanduser())
    if _wants_json(args):
        print(json.dumps({"applied": bool(result.valid), "reason": result.reason}))
        return 0 if result.valid else 1
    if result.valid:
        print("License applied. The trial nag is now silenced on all surfaces.")
        return 0
    print(f"License rejected: {result.reason}", file=sys.stderr)
    return 1


def _cmd_license_status(args: argparse.Namespace) -> int:
    """`provisa license status` — show machine id, trial state, and license validity (REQ-1139)."""
    import datetime

    from provisa.licensing.state import evaluate

    today = datetime.date.today()
    st = evaluate(
        now_epoch=today.toordinal() * 86400,
        today_iso=today.isoformat(),
    )
    if _wants_json(args):
        print(
            json.dumps(
                {
                    "machine_id": st.machine_id,
                    "first_seen": st.first_seen,
                    "elapsed_days": st.elapsed_days,
                    "trial_expired": st.trial_expired,
                    "licensed": st.licensed,
                    "license_reason": st.license_reason,
                }
            )
        )
        return 0
    print(f"Machine ID:   {st.machine_id}")
    print(f"First seen:   {st.first_seen}")
    print(f"Elapsed:      {st.elapsed_days:.1f} days")
    print(f"Trial:        {'EXPIRED' if st.trial_expired else 'active'}")
    print(f"Licensed:     {'yes' if st.licensed else f'no ({st.license_reason})'}")
    return 0


def _cmd_metadata_export(args: argparse.Namespace) -> int:
    """`provisa metadata export` — trigger the running server's on-demand metadata publish.

    A thin client for POST /admin/syncing/publish (REQ-1072/REQ-1074, REQ-2247): the server owns
    the single publish path (entitlement gate, org runtime, snapshot build), so a cron-driven
    export sends exactly what the Syncing page's Publish now sends, to every entry that exports. Under multitenancy the org is
    named by the API host (acme.provisa.org), the same way every other client names it.
    """
    import urllib.error
    import urllib.request

    api = args.api or os.environ.get("PROVISA_API_URL", "http://127.0.0.1:8000")
    token = args.token or os.environ.get("PROVISA_API_TOKEN", "")
    req = urllib.request.Request(
        f"{api.rstrip('/')}/admin/syncing/publish", method="POST", data=b""
    )
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        # B310 wants the scheme pinned: the URL is built from the operator's own --api
        # argument, so it is http(s) by construction, never file:// or a custom handler.
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:  # nosec B310
            payload = json.load(resp)
    except urllib.error.HTTPError as exc:
        print(
            f"publish failed: HTTP {exc.code} — {exc.read().decode(errors='replace')}",
            file=sys.stderr,
        )
        return 1
    except urllib.error.URLError as exc:
        print(f"cannot reach the Provisa API at {api}: {exc.reason}", file=sys.stderr)
        return 1
    if _wants_json(args):
        print(json.dumps(payload))
        return 0 if payload["ok"] else 1
    # REQ-2118: one publish reaches every entry that exports, each reported on its own line.
    for target in payload["entries"]:
        print(
            f"{'ok' if target['ok'] else 'PARTIAL'}: {target['id']} ({target['provider']}) "
            f"published {target['total_published']} assets"
        )
        for err in target["errors"]:
            print(f"  ! {target['id']}: {err['asset']}: {err['message']}", file=sys.stderr)
    return 0 if payload["ok"] else 1


class ApiRefused(SystemExit):
    """The API answered a call with an error status. Still a ``SystemExit`` -- a command that does
    not catch it exits non-zero with the message -- and it carries the status and the body, so a
    command that reports refusals itself (``provisa env``, REQ-1498) can name the rule."""

    def __init__(self, method: str, path: str, status: int, body: str) -> None:
        super().__init__(f"{method} {path} failed: HTTP {status} — {body}")
        self.status = status
        self.body = body


def _api_call(args: argparse.Namespace, method: str, path: str, body: dict | None = None) -> dict:
    """One authenticated call to the Provisa API, returning the decoded JSON.

    The CLI is a THIN CLIENT of the same endpoint the UI calls (REQ-1496): same target, same
    capability check, same report. A deployment pipeline holding a credential that passes that
    check is the organization delegating its own standing, which is the org's decision to make and
    revocable as any other credential is.

    Its callers are the ``provisa env`` commands, each of which takes a required ``--org``. The
    org goes in the X-Org-Provisa header, as the UI sends it: an environment route acts in the org
    its path names only on a request bound to that org (REQ-1327), and a session token names none.
    """
    import urllib.error
    import urllib.request

    api = args.api or os.environ.get("PROVISA_API_URL", "http://127.0.0.1:8000")
    token = args.token or os.environ.get("PROVISA_API_TOKEN", "")
    url = f"{api.rstrip('/')}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, method=method, data=data)
    req.add_header("X-Org-Provisa", args.org)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        # B310 wants the scheme pinned: the URL is built from the operator's own --api
        # argument, so it is http(s) by construction, never file:// or a custom handler.
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:  # nosec B310
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        raise ApiRefused(method, path, exc.code, exc.read().decode(errors="replace")) from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"cannot reach the Provisa API at {api}: {exc.reason}") from exc


def _maintenance_request(args: argparse.Namespace, body: dict | None) -> dict:
    """One call to /admin/platform/maintenance. GET when ``body`` is None, PUT otherwise.

    A thin client, like ``metadata export``: the server owns the wording, the ``started_at`` stamp
    and the ``platform_settings`` gate, so the CLI and the admin tab produce the same notice
    (REQ-1466).
    """
    import urllib.error
    import urllib.request

    api = args.api or os.environ.get("PROVISA_API_URL", "http://127.0.0.1:8000")
    token = args.token or os.environ.get("PROVISA_API_TOKEN", "")
    url = f"{api.rstrip('/')}/admin/platform/maintenance"
    if body is None:
        req = urllib.request.Request(url, method="GET")
    else:
        req = urllib.request.Request(
            url,
            method="PUT",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        # B310 wants the scheme pinned: the URL is built from the operator's own --api
        # argument, so it is http(s) by construction, never file:// or a custom handler.
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:  # nosec B310
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        raise SystemExit(
            f"maintenance request failed: HTTP {exc.code} — {exc.read().decode(errors='replace')}"
        ) from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"cannot reach the Provisa API at {api}: {exc.reason}") from exc


def _print_notice(args: argparse.Namespace, notice: dict) -> None:
    if _wants_json(args):
        print(json.dumps(notice))
        return
    if not notice["active"]:
        print("Maintenance notice: OFF")
        return
    print("Maintenance notice: ON")
    print(f"  Message:  {notice['message']}")
    print(f"  Since:    {notice['started_at'] or 'unknown'}")
    print(f"  Ends at:  {notice['ends_at'] or 'no estimate given'}")


def _cmd_maintenance_on(args: argparse.Namespace) -> int:
    """`provisa maintenance on` — raise the scheduled-downtime banner (REQ-1466).

    The command an operator runs first when planned work takes the data plane down — switching
    ``var.engine_cluster_mode`` replaces the engine cluster and every shard on it (REQ-1465), so
    queries fail for the duration and the failure has to read as scheduled.
    """
    _print_notice(
        args,
        _maintenance_request(
            args, {"active": True, "message": args.message, "ends_at": args.ends_at}
        ),
    )
    return 0


def _cmd_maintenance_off(args: argparse.Namespace) -> int:
    """`provisa maintenance off` — clear the banner once the work is done (REQ-1466)."""
    _print_notice(
        args, _maintenance_request(args, {"active": False, "message": None, "ends_at": None})
    )
    return 0


def _cmd_maintenance_status(args: argparse.Namespace) -> int:
    """`provisa maintenance status` — what the banner is currently saying (REQ-1466)."""
    _print_notice(args, _maintenance_request(args, None))
    return 0


_SUPPORTED_PY = (3, 12)


def _require_supported_interpreter() -> None:
    """Abort ``provisa run`` on a platform the embedded runtime cannot boot on.

    The native control plane and telemetry store are an embedded PostgreSQL (REQ-1535) supplied by
    pgserver, which publishes cp39-cp312 wheels for linux x86_64 / macOS / win_amd64 and no sdist.
    pyproject encodes that matrix (requires-python <3.13 plus a linux-aarch64 marker) so pip refuses
    or omits it, but a source checkout or hand-built venv bypasses the resolver — those must die HERE
    with the fix, not 60 frames deep in ModuleNotFoundError: pixeltable_pgserver.
    """
    if sys.version_info[:2] != _SUPPORTED_PY:
        _abort_unsupported_interpreter()
    if importlib.util.find_spec("pixeltable_pgserver") is None:
        raise SystemExit(
            "Provisa's embedded PostgreSQL control plane needs pgserver, which is not installed "
            f"for this platform ({sys.platform}/{platform.machine()}).\n"
            "pgserver publishes wheels for linux x86_64, macOS and Windows x86_64 only — there is "
            "no linux/aarch64 build and no source distribution, so the embedded (`provisa run`) "
            "tier does not run here.\n"
            "Use an x86_64 host, or run the container tier, which uses a real PostgreSQL control "
            "plane instead of the embedded one."
        )


def _abort_unsupported_interpreter() -> None:
    """The interpreter half of :func:`_require_supported_interpreter`."""
    have = "%d.%d" % sys.version_info[:2]
    want = "%d.%d" % _SUPPORTED_PY
    raise SystemExit(
        f"Provisa requires Python {want}; this interpreter is {have} ({sys.executable}).\n"
        f"The embedded PostgreSQL control plane is supplied by pgserver, which ships no wheel for "
        f"{have} (and no source distribution), so the runtime cannot start.\n"
        f"Create the environment on {want} and reinstall:\n"
        f"    python{want} -m venv .venv && .venv/bin/pip install 'provisa[embedded]'"
    )


def _cmd_pg_ext_install(args: argparse.Namespace) -> int:  # REQ-1873
    from provisa_pg_ext import ext_root  # type: ignore[import-not-found]  # the provisa-pg-ext wheel

    from provisa.pg_extensions.external_install import (
        BundleUnavailable,
        DockerTarget,
        LocalTarget,
        apply_preload,
        create_extensions,
        install,
    )

    target = DockerTarget(args.docker) if args.docker else LocalTarget()
    try:
        installed = install(target, ext_root())
    except BundleUnavailable as exc:
        print(f"Nothing installed: {exc}", file=sys.stderr)
        return 2
    as_json = _wants_json(args)
    if not as_json:
        print(f"Installed {', '.join(installed.extensions)} into {target.label}.")
    if not args.create:
        preloaded = apply_preload(target, args.user, args.database, installed.needs_preload)
        if as_json:
            print(
                json.dumps(
                    {
                        "installed": list(installed.extensions),
                        "target": target.label,
                        "preload_extended": bool(preloaded),
                        "needs_restart_for": list(installed.needs_preload) if preloaded else [],
                    }
                )
            )
        elif preloaded:
            print(
                f"{', '.join(installed.needs_preload)} must be preloaded: shared_preload_libraries "
                "was extended. Restart the server, then run again with --create."
            )
        else:
            print("Run again with --create to create the extensions.")
        return 0
    outcome = create_extensions(target, args.user, args.database, installed.extensions)
    if as_json:
        print(
            json.dumps(
                {
                    "installed": list(installed.extensions),
                    "target": target.label,
                    "created": {n: e is None for n, e in outcome.items()},
                    "errors": {n: e for n, e in outcome.items() if e is not None},
                }
            )
        )
        return 0 if all(e is None for e in outcome.values()) else 1
    for name, error in outcome.items():
        print(f"  {name}: {'created' if error is None else 'NOT created: ' + error}")
    return 0 if all(e is None for e in outcome.values()) else 1


def _cmd_run(args: argparse.Namespace) -> int:
    _require_supported_interpreter()
    data_dir = Path(args.data_dir).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)

    # Control-plane schema currency (V1 has no migrations). --reset wipes the native DBs first;
    # otherwise detect drift up front and fail loud with the fix, rather than dying inside uvicorn's
    # swallowed lifespan ("no such column: ...").
    if args.reset:
        removed = _reset_control_plane(data_dir)
        if removed:
            print(f"  · reset control plane: dropped {', '.join(removed)} (rebuilt on start)")

    demo_cfg: Path | None = None
    if args.demo:
        try:
            demo_cfg = _apply_demo_config()
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    else:
        _apply_install_config()
    # The launch environment starts the embedded plane and publishes its URLs, so drift is read
    # after it and not before: the check needs the socket the resolver has just chosen (REQ-1535).
    notes = _apply_embedded_env(data_dir)
    drift = _control_plane_drift()
    if drift:
        print(
            f"Control-plane store at {data_dir} is from an older Provisa (missing {drift}) and V1 "
            f"has no migrations.\nRe-run with --reset to rebuild it:  provisa run"
            f"{' --demo' if args.demo else ''} --reset",
            file=sys.stderr,
        )
        return 1

    print("Provisa (embedded) starting — no Docker, no Node.")
    if demo_cfg is not None:
        print(f"  demo: {demo_cfg.name} — pet-store + shelter sample domains (embedded SQLite)")
    for note in notes:
        print(f"  · {note}")
    print(f"  UI:  http://127.0.0.1:{args.ui_port}")
    print(f"  API: http://127.0.0.1:{args.api_port}")

    try:
        asyncio.run(
            _serve(
                args.host,
                args.api_port,
                args.ui_port,
                demo=args.demo,
                open_browser=not args.no_browser,
            )
        )
    except KeyboardInterrupt:
        print("\nProvisa stopped.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Every command, each with the options all of them share (REQ-2222)."""
    parser = argparse.ArgumentParser(
        prog="provisa",
        description="Provisa embedded runtime",
        epilog="`provisa exit-codes` documents what each command's exit codes mean.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Start the embedded Provisa system (API + UI)")
    run.add_argument(
        "--demo",
        action="store_true",
        help="Deploy the bundled demo (pet-store + shelter sample federation over embedded SQLite)",
    )
    run.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    run.add_argument("--api-port", type=int, default=8000, help="API port (default: 8000)")
    run.add_argument("--ui-port", type=int, default=3000, help="UI port (default: 3000)")
    run.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open a browser when the UI is ready (still prints the URL)",
    )
    run.add_argument(
        "--reset",
        action="store_true",
        help="Rebuild the embedded control-plane store before starting (discards local "
        "control-plane state; use after a Provisa upgrade if startup reports a schema mismatch)",
    )
    run.add_argument(
        "--data-dir",
        default=str(_DEFAULT_DATA_DIR),
        help=f"State directory for the embedded control plane (default: {_DEFAULT_DATA_DIR})",
    )
    run.add_argument(
        "--mode",
        choices=("every", "query", "coordinator"),
        default=None,
        help="Process mode: every (default) serves requests and does the background "
        "work; query only serves requests; coordinator only does the background work",
    )
    run.add_argument(
        "--region",
        default=None,
        help="The platform region this node serves; required when the platform "
        "declares regions, refused when it declares none",
    )
    run.set_defaults(func=_cmd_run)

    # REQ-1139: offline license application + status.
    lic = sub.add_parser("license", help="Manage the Provisa license (offline)")
    lic_sub = lic.add_subparsers(dest="license_command", required=True)
    lic_apply = lic_sub.add_parser("apply", help="Verify and install a license file")
    lic_apply.add_argument("file", help="Path to the license.json issued by provisa.dev")
    lic_apply.set_defaults(func=_cmd_license_apply)
    lic_status = lic_sub.add_parser(
        "status", help="Show machine id, trial state, and license status"
    )
    lic_status.set_defaults(func=_cmd_license_status)

    meta = sub.add_parser("metadata", help="Governed-metadata operations")
    meta_sub = meta.add_subparsers(dest="metadata_command", required=True)
    meta_export = meta_sub.add_parser(
        "export",
        help="Publish the full metadata snapshot to the org's configured catalog "
        "(the on-demand reconcile, runnable from cron)",
    )
    meta_export.add_argument(
        "--api",
        default=None,
        help="Provisa API base URL (default: $PROVISA_API_URL or http://127.0.0.1:8000). "
        "Under multitenancy the host names the org (acme.provisa.org)",
    )
    meta_export.add_argument(
        "--token",
        default=None,
        help="Bearer token for an identity holding org_settings (default: $PROVISA_API_TOKEN; "
        "unauthenticated deployments need none)",
    )
    meta_export.add_argument(
        "--timeout", type=int, default=300, help="Publish timeout in seconds (default: 300)"
    )
    meta_export.set_defaults(func=_cmd_metadata_export)

    # REQ-1496: the deploy, as a command, so a deployment pipeline can perform it. The rule is not
    # that a machine may never deploy -- it is that a deploy is always an invocation carrying an
    # identity against a named control plane, never something a control plane does to itself on
    # noticing a commit.
    # REQ-1873: stage the bundled extensions into the operator's own Postgres.
    pgext = sub.add_parser("pg-ext", help="Bundled Postgres extensions")
    pgext_sub = pgext.add_subparsers(dest="pg_ext_command", required=True)
    pgext_install = pgext_sub.add_parser(
        "install",
        help="Install the bundled extensions into your own Postgres (Docker or this machine)",
    )
    where = pgext_install.add_mutually_exclusive_group(required=True)
    where.add_argument("--docker", metavar="CONTAINER", help="a running Postgres container")
    where.add_argument(
        "--local", action="store_true", help="the Postgres whose pg_config is on PATH"
    )
    pgext_install.add_argument("--user", default="postgres", help="database user for SQL steps")
    pgext_install.add_argument("--database", default="postgres", help="database for SQL steps")
    pgext_install.add_argument(
        "--create",
        action="store_true",
        help="after a restart, CREATE EXTENSION for every installed extension",
    )
    pgext_install.set_defaults(func=_cmd_pg_ext_install)

    # REQ-1498: every environment operation, each a call to the API the UI calls.
    from provisa.cli_envs import register as register_env

    register_env(sub)

    # REQ-2222: drive and explain a query in any language against a running instance.
    from provisa.cli_query import register as register_query

    register_query(sub)

    # REQ-2222: one generic call to anything else the API offers.
    from provisa.cli_api import register as register_api

    register_api(sub)

    # REQ-2221: an organization's own code connectors, built wherever the operator runs this.
    from provisa.cli_connector import register as register_connector

    register_connector(sub)

    # REQ-1984: read a code source's working tree as Provisa does, before anything is registered.
    from provisa.cli_code import register as register_code

    register_code(sub)

    # REQ-2222: the commands that move the config: validate, diff, apply, export, promote.
    from provisa.cli_config import register as register_config

    register_config(sub)

    # REQ-1299/REQ-2291: the host-side grant that recovers a deployment whose only platform_admin
    # is unreachable.
    from provisa.cli_platform_admin import register as register_platform_admin

    register_platform_admin(sub)

    # REQ-1466: the same on/off control the platform admin has in the UI, runnable from a deploy
    # script — the banner goes up before the engine-cluster switch (REQ-1465) and down after it,
    # and neither step should need a browser.
    maint = sub.add_parser(
        "maintenance", help="Raise or clear the deployment's scheduled-maintenance banner"
    )
    maint_sub = maint.add_subparsers(dest="maintenance_command", required=True)
    maint_on = maint_sub.add_parser("on", help="Show the scheduled-maintenance banner")
    maint_on.add_argument(
        "--message",
        default=None,
        help="Override the deployment's standard wording (default: the server's standard message)",
    )
    maint_on.add_argument(
        "--ends-at",
        default=None,
        help="ISO-8601 instant the work is expected to end, e.g. 2026-08-14T22:30:00Z "
        "(default: state that no estimate is being offered)",
    )
    maint_on.set_defaults(func=_cmd_maintenance_on)
    maint_off = maint_sub.add_parser("off", help="Clear the scheduled-maintenance banner")
    maint_off.set_defaults(func=_cmd_maintenance_off)
    maint_status = maint_sub.add_parser("status", help="Show the current maintenance notice")
    maint_status.set_defaults(func=_cmd_maintenance_status)
    for p in (maint_on, maint_off, maint_status):
        p.add_argument(
            "--api",
            default=None,
            help="Provisa API base URL (default: $PROVISA_API_URL or http://127.0.0.1:8000)",
        )
        p.add_argument(
            "--token",
            default=None,
            help="Bearer token for an identity holding platform_settings "
            "(default: $PROVISA_API_TOKEN)",
        )
        p.add_argument(
            "--timeout", type=int, default=30, help="Request timeout in seconds (default: 30)"
        )

    # REQ-2222: contexts; can-i, wait, schema, completion and exit-codes; then what every command
    # shares, added last so that it reaches every command registered above.
    from provisa.cli_context import register as register_context
    from provisa.cli_operate import register as register_operate, share_options

    register_context(sub)
    register_operate(sub, parser)
    share_options(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Importing provisa has already pointed zoneinfo at the pinned tzdata package (PYTHONTZPATH
    # empty, inherited by the servers started here; provisa/__init__.py).
    args = build_parser().parse_args(argv)
    if args.command == "run":
        # REQ-1916/1922: the mode and region reach the process the command starts (and any worker
        # it spawns) the same way a launch that bypasses the command gives them: the environment.
        if args.mode is not None:
            os.environ["PROVISA_MODE"] = args.mode
        if args.region is not None:
            os.environ["PROVISA_REGION"] = args.region
    from provisa.cli_operate import dispatch

    return dispatch(args)


if __name__ == "__main__":
    sys.exit(main())
