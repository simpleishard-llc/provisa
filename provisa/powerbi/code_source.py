# Copyright (c) 2026 Kenneth Stott
# Canary: 8d5b2e7f-4c13-4a96-b0e1-5f27c9a8d3b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Power BI source as a built-in Python code source (REQ-2495, REQ-2267).

Power BI's metadata is reached through the admin scanner, an asynchronous call (start, look at its
status, fetch its result) whose answer nests every model in its workspace, and through Fabric's
long running definition calls: no list an OpenAPI brand maps to a table. So the source is a
built-in code source, as the OData source is: saving one writes an entry module whose
``@discover`` declares its tables (provisa/powerbi/scan.py ``TABLES``) and the relationships
between them, beside a configuration holding where it reads, the workspaces, the days of activity,
and its service principal, the client secret as the declared secret it is read from at each call
(provisa/codesource/credentials.py).

It is PULL: each read reads the APIs (provisa/powerbi/api.py). One read of the APIs answers every
table, so a snapshot is held for :data:`SNAPSHOT_HELD_S`, the time one refresh of the source's
tables takes, and read once for all of them.

The activity log's table holds a usage log (REQ-2451): :data:`ACTIVITY_LOG` maps its columns to
the common view's values, the Power BI user who took each action its ``end_user``.
"""

# Requirements: REQ-2495, REQ-2267, REQ-2451
from __future__ import annotations

import json
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from provisa.powerbi.api import Settings, checked_scope
from provisa.powerbi.scan import Snapshot

#: The code source's entry module and the configuration written beside it.
ENTRY = "powerbi_source"
CONFIG_FILE = "powerbi_source.json"
_TEMPLATE = Path(__file__).with_name(f"{ENTRY}.py")

#: The fields the configuration must give.
CONFIG_FIELDS = ("source_id", "api_url", "fabric_url", "auth", "workspaces", "activity_days")
#: The service principal's auth: its kind and the fields it gives.
AUTH_TYPE = "oauth2_client_credentials"
AUTH_FIELDS = ("token_url", "client_id", "client_secret")
#: The auth field that is its credential.
CREDENTIAL_FIELD = "client_secret"
#: How long one read of the APIs answers every table's read.
SNAPSHOT_HELD_S = 300.0

#: The activity log's table, as a usage log (REQ-2451): content viewed, by whom.
ACTIVITY_TABLE = "activity_events"
ACTIVITY_LOG: dict[str, Any] = {
    "kind": "usage",
    "mapping": {
        "statement_id": "id",
        "executed_at": "creation_time",
        "end_user": "user_id",
        "content_type": "artifact_kind",
        "content_id": "report_id",
        "outcome": "is_success",
    },
}


class ConfigRefused(ValueError):
    """The Power BI code source's configuration lacks or misstates a field it must give."""


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Power BI source's configuration lacks {', '.join(missing)}")
    return config


def checked_auth(auth: Any) -> dict:
    """The source's auth: a service principal's client credentials, or refused by name."""
    if not isinstance(auth, dict) or auth.get("type") != AUTH_TYPE:
        raise ConfigRefused(
            f"a Power BI source signs in as a service principal: auth of type {AUTH_TYPE}"
        )
    missing = [f for f in AUTH_FIELDS if not auth.get(f)]
    if missing:
        raise ConfigRefused(f"the Power BI source's auth gives no {', '.join(missing)}")
    return auth


def _held_auth(auth: Any, source_id: str) -> tuple[dict | None, dict[str, str]]:
    from provisa.codesource.credentials import held_as_reference

    return held_as_reference(
        checked_auth(auth), CREDENTIAL_FIELD, f"the Power BI source {source_id}"
    )


def declared_secrets(source_id: str, auth: Any) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its client secret, the
    reference as configured; refused by name when the secret is not a reference."""
    return _held_auth(auth, source_id)[1]


def configuration(source_id: str, path: str, mapping: dict) -> dict:
    """The code's configuration from the source as saved: its ``path`` the Power BI REST root,
    and its mapping's Fabric REST root, auth, workspaces and days of activity."""
    missing = [f for f in ("fabric_url", "auth", "workspaces", "activity_days") if f not in mapping]
    if missing:
        raise ConfigRefused(f"the Power BI source {source_id} gives no {', '.join(missing)}")
    declared_secrets(source_id, mapping["auth"])  # a literal secret refused before anything else
    config = {
        "source_id": source_id,
        "api_url": path.rstrip("/"),
        "fabric_url": str(mapping["fabric_url"]).rstrip("/"),
        "auth": mapping["auth"],
        "workspaces": [str(w) for w in mapping["workspaces"]],
        "activity_days": int(mapping["activity_days"]),
    }
    checked_scope(tuple(config["workspaces"]), config["activity_days"])
    return config


def write_code(code_dir: Path, source_id: str, config: dict) -> Path:
    """The code in ``code_dir``: the entry module and ``config`` beside it, its client secret
    written as the declared secret it is read from, never as a value or a reference."""
    _checked(config)
    held, _ = _held_auth(config["auth"], source_id)
    code_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_TEMPLATE, code_dir / f"{ENTRY}.py")
    (code_dir / CONFIG_FILE).write_text(json.dumps({**config, "auth": held}, indent=1))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


def settings(config: dict, client_secret: str) -> Settings:
    """What a read of ``config`` reads, the client secret given its value."""
    auth = checked_auth(config["auth"])
    return Settings(
        api_url=config["api_url"],
        fabric_url=config["fabric_url"],
        token_url=auth["token_url"],
        client_id=auth["client_id"],
        client_secret=client_secret,
        workspaces=tuple(config["workspaces"]),
        activity_days=config["activity_days"],
    )


async def read_snapshot(source_id: str, given: Settings, now: datetime) -> Snapshot:
    """One read of the APIs, as rows and models."""
    import httpx

    from provisa.powerbi.api import read
    from provisa.powerbi.scan import snapshot

    async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
        result, definitions, events = await read(client, given, now)
    return snapshot(source_id, result, definitions, events)


@dataclass
class _Held:
    snapshot: Snapshot
    until: float


_held: dict[str, _Held] = {}
_lock = threading.Lock()


async def read_table(config: dict, name: str) -> list[dict]:
    """The table ``name``'s rows: from the snapshot held, or a new read of the APIs."""
    from provisa.codesource.credentials import resolved

    key = json.dumps(config, sort_keys=True)
    with _lock:
        held = _held.get(key)
    if held is None or held.until <= time.monotonic():
        auth = resolved(config["auth"])
        assert auth is not None  # checked_auth: a Power BI source always signs in
        given = settings(config, auth[CREDENTIAL_FIELD])
        snap = await read_snapshot(config["source_id"], given, datetime.now(UTC))
        held = _Held(snap, time.monotonic() + SNAPSHOT_HELD_S)
        with _lock:
            _held[key] = held
    return held.snapshot.rows[name]
