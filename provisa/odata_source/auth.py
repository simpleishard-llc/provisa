# Copyright (c) 2026 Kenneth Stott
# Canary: f95e932e-1836-4c66-ba25-41552305a1dd
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OData source's auth (REQ-2192): how its credential is presented on each request.

The kinds a source's ``auth`` takes: ``bearer`` (a token), ``basic`` (a user and a password),
``header`` (a token sent bare in a header the auth names: SAP's ``APIKey``), and
``oauth2_client_credentials`` (a client id and secret exchanged at ``token_url`` for a bearer
token, as SAP's communication arrangements give them; REQ-2192, amended 2026-11-30). Each names
its credential in one field (:data:`AUTH_CREDENTIAL`), held as a secret reference
(provisa/codesource/credentials.py).

An exchanged token is held for the life its issuer states and asked for again after it; one whose
issuer states none is used for that request only.
"""

# Requirements: REQ-2192
from __future__ import annotations

import threading
import time

from provisa.graphql_remote.discovered import AUTH_CREDENTIAL as _GRAPHQL_CREDENTIAL
from provisa.core.url_redaction import shown_address  # REQ-1575
from provisa.security.redaction import note_token_answer, stated_life

#: The OAuth client-credentials auth kind.
OAUTH = "oauth2_client_credentials"
#: Each auth kind's credential field.
AUTH_CREDENTIAL = {**_GRAPHQL_CREDENTIAL, OAUTH: "client_secret"}
#: The fields each auth kind gives besides its type.
AUTH_FIELDS = {
    "bearer": ("token",),
    "basic": ("username", "password"),
    "header": ("header", "token"),
    OAUTH: ("token_url", "client_id", "client_secret"),
}
#: A token is asked for again this long before its stated end.
_EARLY_S = 30.0

_held: dict[tuple[str, str], tuple[str, float]] = {}
_lock = threading.Lock()


class AuthRefused(ValueError):
    """An auth the OData source does not take, by name."""


def checked(auth: dict | None) -> dict | None:
    """``auth`` as a source keeps it: refused by name when its kind is unknown or it lacks a field
    its kind gives."""
    if auth is None:
        return None
    kind = auth.get("type")
    if kind not in AUTH_FIELDS:
        raise AuthRefused(f"the OData source's auth type {kind!r} is unknown")
    missing = [f for f in AUTH_FIELDS[kind] if not auth.get(f)]
    if missing:
        raise AuthRefused(f"the OData source's {kind} auth gives no {', '.join(missing)}")
    return auth


def _token(auth: dict) -> str:
    """A bearer token for ``auth``'s client (its secret read), held for its stated life."""
    import httpx

    key = (auth["token_url"], auth["client_id"])
    with _lock:
        held = _held.get(key)
    if held is not None and held[1] > time.monotonic():
        return held[0]
    form = {
        "grant_type": "client_credentials",
        "client_id": auth["client_id"],
        "client_secret": auth["client_secret"],
    }
    resp = httpx.post(auth["token_url"], data=form, timeout=30.0)
    if resp.status_code >= 400:
        raise AuthRefused(
            f"the OAuth token endpoint {shown_address(auth['token_url'])} "
            f"answered {resp.status_code}: {resp.text}"
        )
    body = resp.json()
    note_token_answer(body, f"{auth['token_url']} {auth['client_id']}")
    token = body["access_token"]
    life = stated_life(body)
    if life is not None:
        with _lock:
            _held[key] = (token, time.monotonic() + life - _EARLY_S)
    return token


def auth_headers(auth: dict | None) -> dict:
    """The headers that present ``auth``'s credential (its value read, not its reference)."""
    from provisa.graphql_remote.introspect import _build_headers

    if auth is None:
        return {}
    if auth["type"] == OAUTH:
        return {"Authorization": f"Bearer {_token(auth)}"}
    return _build_headers(auth)
