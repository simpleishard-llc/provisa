# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7a64f1-93cd-4e58-8f0e-5a2c7d1be436
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The connection an engine's attach of a source was made of (REQ-1914).

An attach belongs to its connection: a source given another one has its old attach removed before
the new one is made. A backend compares :func:`connection_of`; an engine that keeps its attach
objects past the process that made them (a PostgreSQL or ClickHouse server) also carries
:func:`connection_mark` on each, so a process that starts later knows what each was made of.

An environment may read a source under prod's catalog name (a cloned environment's unchanged
sources, REQ-1529): the attach is prod's, and the environment never replaces it
(:func:`is_prods`, :class:`AttachedElsewhere`)."""

# Requirements: REQ-1914, REQ-1529

from __future__ import annotations

import functools
import hashlib
import json
from typing import Any

# What decides which database a source is read from, and as whom. Not its pool sizes or live-read
# cap, which size the connection and change nothing it reaches.
_FIELDS = (
    "host",
    "port",
    "base_url",
    "database",
    "username",
    "password",
    "path",
    "federation_hints",
    "mapping",
    "download_from",
)

_MARK_PREFIX = "provisa:"
_MARK_ROUNDS = 100_000


class AttachedElsewhere(RuntimeError):
    """The engine's attach of this name is of prod's connection, and the environment reading
    under it has another."""

    def __init__(self, source_id: str) -> None:
        super().__init__(
            f"source {source_id!r} is attached under prod's connection, and this environment "
            "has another; it is read again once the environment has an attach of its own"
        )


def connection_of(source: Any) -> str:
    """``source``'s connection as one comparable text: its type and :data:`_FIELDS`, an absent
    one and an empty one the same (a configuration says '' where a row says NULL)."""
    kind = source.type.value
    held = [getattr(source, name, None) or None for name in _FIELDS]
    return json.dumps([kind, *held], sort_keys=True, default=str)


def connection_mark(source: Any) -> str:
    """What an engine object made for ``source`` carries of its resolved connection: a slow
    digest salted with the catalog name, as the engine's other users can read it and the
    connection holds a password."""
    from provisa.core.secrets import resolve_secrets

    # A replica build hands its source over with the hints as written; the walk resolves them.
    hints = {
        k: resolve_secrets(v) if isinstance(v, str) else v
        for k, v in (getattr(source, "federation_hints", None) or {}).items()
    }
    fields = {name: getattr(source, name, None) or None for name in _FIELDS}
    fields["federation_hints"] = hints or None
    return _digest(json.dumps(fields, sort_keys=True, default=str), source.catalog)


@functools.lru_cache(maxsize=1024)
def _digest(connection: str, catalog: str) -> str:
    made = hashlib.pbkdf2_hmac("sha256", connection.encode(), catalog.encode(), _MARK_ROUNDS)
    return _MARK_PREFIX + made.hex()


def is_prods(catalog: str) -> bool:
    """Whether ``catalog`` names an attach that is not the bound environment's own: work bound to
    an environment reads its own sources under names carrying it (``org_prefixed_catalog``)."""
    from provisa.compiler.naming import org_prefixed_catalog
    from provisa.core.environments import PROD
    from provisa.core.request_context import active_env, require_current_org

    env = active_env()
    if env == PROD:
        return False
    org = require_current_org()
    return not catalog.startswith(org_prefixed_catalog(org, "", default_org=org, env=env))
