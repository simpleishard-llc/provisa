# Copyright (c) 2026 Kenneth Stott
# Canary: da0added-26bf-42d0-9a25-d90e3d989148
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The cloud node's engine-path probe: run by verify_engine (scripts/cloud-node-lib.sh) inside the
API container as ``python - <pin>``, with no account and no token.

A release deploy resets the control plane to zero accounts, so the probe cannot ask the public site
as a user. It runs the app's own engine resolution instead, in the container whose environment
the app runs on: the engine kind the app selects must be the pin; the boot shard is woken exactly as
a query wakes it (``engine_wake.ensure_shard_awake``), which records the ready coordinator pod's
address; the address is the one the app dials (``configured_engine_endpoint``); one statement runs
there as the app's engine principal for the bootstrap org. Trino gives every coordinator start a
random id that is also the suffix of each query id it issues (``trino_lifecycle.coordinator_start``),
so a query id ending in the id that coordinator reports proves the statement was answered by the
pinned engine at that address, not merely that something answered.

The probe is a process of its own, so it loads what the app's startup loads before a wake: the
platform fake key (REQ-1494), which waking a provisioned shard hands to it (k8s_provisioner's
fake-key Secret). It is read from the platform control plane the app uses, opened from the
container's own config, exactly as the app's startup reads it (``platform_key.ensure``)."""

from __future__ import annotations

import asyncio
import sys

#: Seconds the statement and the coordinator read may take. The wake has already waited out a cold
#: start, so this bounds a coordinator that is up but slow to answer its first statement.
_ANSWER_TIMEOUT = 240


#: Seconds a cold Trino shard may keep answering SERVER_STARTING_UP ("Trino server is still
#: initializing") after the wake saw its coordinator pod ready. verify_engine states a cold start
#: of ~90s; twice that bounds it. Only this error name is retried; any other error fails at once.
_COLD_START_BOUND = 180
_COLD_START_ERROR = "SERVER_STARTING_UP"
_COLD_START_INTERVAL = 5


def run_statement(
    connect,
    statement,
    *,
    bound=_COLD_START_BOUND,
    interval=_COLD_START_INTERVAL,
    sleep=None,
    clock=None,
):
    """Execute ``statement`` on a fresh cursor from ``connect()``, returning (rows, query_id).
    Retries only TrinoQueryError SERVER_STARTING_UP until ``bound`` seconds pass, then raises the
    last such error."""
    import time

    from trino.exceptions import TrinoQueryError

    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + bound
    while True:
        try:
            cursor = connect().cursor()
            cursor.execute(statement)
            return cursor.fetchall(), cursor.query_id
        except TrinoQueryError as exc:
            if exc.error_name != _COLD_START_ERROR or clock() + interval > deadline:
                raise
            print(f"coordinator still starting ({_COLD_START_ERROR}); retrying", file=sys.stderr)
            sleep(interval)


async def _load_platform_fake_key() -> None:
    """The platform fake key, held by this process as the app's startup holds it (app.py: the
    platform plane from the config's control_plane section, bound for deployment settings, then
    ``platform_key.ensure``)."""
    from provisa.core import deployment_settings
    from provisa.core.config_loader import load_control_plane
    from provisa.core.config_location import config_path_str
    from provisa.core.control_plane import bring_up_platform
    from provisa.core.database import create_engine_from_url
    from provisa.fakes import platform_key
    from provisa.fakes.digest import set_key

    cp = load_control_plane(config_path_str())
    # The app's own platform plane, already laid out by the running app: connected, not initialised.
    db = await bring_up_platform(
        create_engine_from_url(cp.resolved_platform_url(), pool_size=1, max_overflow=0),
        org_id=cp.resolved_org_id(),
        initialise=False,
    )
    deployment_settings.bind(db)
    set_key(platform_key.ensure(db))


async def _wake(shard: str) -> None:
    from provisa.federation import engine_wake

    await _load_platform_fake_key()
    await engine_wake.ensure_shard_awake(shard)


def main(argv: list[str]) -> int:
    import trino

    from provisa.core import settings_registry
    from provisa.federation import engine_wake
    from provisa.federation.engine import configured_engine_endpoint, configured_engine_kind
    from provisa.federation.trino_lifecycle import ENGINE_USER, coordinator_start, engine_source

    (pin,) = argv
    kind = configured_engine_kind()
    if kind != pin:
        print(f"the app selects engine {kind!r}, not the pinned {pin!r}", file=sys.stderr)
        return 1
    shard = engine_wake.boot_shard()
    asyncio.run(_wake(shard))
    host, port = configured_engine_endpoint()
    kwargs = {
        "host": host,
        "port": port,
        "user": ENGINE_USER,
        "source": engine_source(settings_registry.value("control_plane.org_id")),
        "catalog": "system",
        "http_scheme": "http",
        "request_timeout": _ANSWER_TIMEOUT,
    }
    rows, query_id = run_statement(lambda: trino.dbapi.connect(**kwargs), "SELECT 1 AS ok")
    identity = coordinator_start(kwargs, _ANSWER_TIMEOUT, fresh=True)
    coordinator_id = identity.rsplit("/", 1)[1]
    if rows != [[1]]:
        print(f"{identity} answered SELECT 1 AS ok with {rows!r}", file=sys.stderr)
        return 1
    if not query_id.endswith(f"_{coordinator_id}"):
        print(f"query {query_id} was not issued by the coordinator at {identity}", file=sys.stderr)
        return 1
    print(f"engine={kind} shard={shard} coordinator={identity} query={query_id} ok=1")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
