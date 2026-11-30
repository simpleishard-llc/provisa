# Copyright (c) 2026 Kenneth Stott
# Canary: d7895a0f-7d4b-4beb-ba9a-b3b75292d213
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OData table's writes (REQ-2192, amended 2026-11-27 and 2026-11-30): inserts, updates and
deletes on an entity set, each offered only where the table's write settings tick it.

- An insert POSTs each row to the entity set: the columns the statement gives, as the service's
  JSON writes them.
- An update names each row by its key -- ``Set('1')``, or ``Set(A='1',B='2')`` for a composite key
  -- and sends the changed columns: MERGE on V2, PATCH on V4.
- A delete names each row by its key and DELETEs it.

Values are written as each version's JSON writes them: V2's ``/Date(ms)/`` for an
``Edm.DateTime``, an ``Edm.Decimal`` and an ``Edm.Int64`` as strings on both (V4 says so with
``IEEE754Compatible=true``).

THE CSRF TOKEN. A service that guards its writes with a CSRF token, as SAP Gateway does, answers a
write without one 403 with ``x-csrf-token: Required``. A source whose brand states it (``csrf``:
SAP) fetches a token before its first write, always: a GET of the service root with
``X-CSRF-Token: Fetch``, keeping the session cookie the token is bound to. Any source whose write
is refused that way fetches a token and sends the write again, once; a second refusal fails the
write with the service's answer. The token and its cookie are kept for the rest of the call.

A write the service refuses fails with the service's own message (:class:`ODataError`).
"""

# Requirements: REQ-2192, REQ-2100
from __future__ import annotations

import datetime
import decimal
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from provisa.odata_source.reader import ODataError, literal, value_of, with_params

INSERT, UPDATE, DELETE = "insert", "update", "delete"
WRITES = (INSERT, UPDATE, DELETE)
#: The header a CSRF token is asked for and sent in, and the answer that asks for one.
CSRF_HEADER = "X-CSRF-Token"
CSRF_FETCH = "Fetch"
CSRF_REQUIRED = "required"


@dataclass(frozen=True)
class Target:
    """Where a table's writes go: the service root, its entity set, its columns ``(name, Edm
    type)`` and key, the version it speaks, the source's query parameters, and whether its brand
    fetches a CSRF token before the first write."""

    root: str
    entity_set: str
    columns: tuple[tuple[str, str], ...]
    key: tuple[str, ...]
    v2: bool
    params: tuple[tuple[str, str], ...]
    csrf: bool


def _ms(when: datetime.datetime) -> int:
    utc = when if when.tzinfo else when.replace(tzinfo=datetime.UTC)
    return int(utc.timestamp() * 1000)


def payload_value(edm: str, raw: Any, v2: bool) -> Any:
    """A column's value as the service's JSON writes it."""
    if raw is None:
        return None
    typed = value_of(edm, raw)
    if edm in ("Edm.Decimal", "Edm.Int64"):
        return str(typed)
    if isinstance(typed, datetime.datetime):
        if v2 and edm == "Edm.DateTime":
            return f"/Date({_ms(typed)})/"
        return typed.isoformat().replace("+00:00", "Z")
    if isinstance(typed, datetime.date):
        return typed.isoformat()
    if isinstance(typed, decimal.Decimal):
        return str(typed)
    return typed


def payload(target: Target, row: dict) -> dict:
    """The columns ``row`` gives, as the service's JSON writes them; a column the table does not
    have is refused by name."""
    edm = dict(target.columns)
    unknown = sorted(set(row) - set(edm))
    if unknown:
        raise ODataError(f"{target.entity_set}: it has no column {unknown[0]}")
    return {name: payload_value(edm[name], value, target.v2) for name, value in row.items()}


def key_path(target: Target, key: dict) -> str:
    """The resource path naming the row whose key is ``key``."""
    edm = dict(target.columns)
    written = []
    for name in target.key:
        if name not in key:
            raise ODataError(f"{target.entity_set}: a row is named by {name}, which is not given")
        found = literal(edm[name], key[name], v2=target.v2)
        if found is None or found == "null":
            raise ODataError(
                f"{target.entity_set}: its key {name} {key[name]!r} cannot be written in a URL"
            )
        written.append(found)
    if len(written) == 1:
        predicate = written[0]
    else:
        predicate = ",".join(f"{n}={v}" for n, v in zip(target.key, written, strict=True))
    return f"{target.entity_set}({quote(predicate, safe=chr(39) + ',=:')})"


def _message(resp: Any) -> str:
    try:
        message = resp.json()["error"]["message"]
        if isinstance(message, dict):  # V2: {"lang": ..., "value": ...}
            message = message["value"]
    except (ValueError, KeyError, TypeError):
        message = resp.text
    return str(message)


class Session:
    """One call's writes: one HTTP client (its cookies kept), and the CSRF token once fetched."""

    def __init__(self, target: Target, headers: dict, client: Any) -> None:
        self.target = target
        self.headers = headers
        self.client = client
        self.token: str | None = None

    def _url(self, path: str) -> str:
        return with_params(f"{self.target.root}/{path}", self.target.params)

    async def fetch_token(self) -> None:
        resp = await self.client.get(
            self._url(""), headers={**self.headers, CSRF_HEADER: CSRF_FETCH}
        )
        token = resp.headers.get(CSRF_HEADER)
        if resp.status_code >= 400 or not token or token.lower() == CSRF_REQUIRED:
            raise ODataError(
                f"{self.target.entity_set}: the OData service gave no CSRF token for the write "
                f"(it answered {resp.status_code}: {_message(resp)})"
            )
        self.token = token

    async def send(self, method: str, path: str, body: dict | None) -> None:
        if self.target.csrf and self.token is None:
            await self.fetch_token()
        resp = await self._send(method, path, body)
        refused = resp.status_code == 403 and (
            resp.headers.get(CSRF_HEADER, "").lower() == CSRF_REQUIRED
        )
        if refused:
            await self.fetch_token()
            resp = await self._send(method, path, body)
        if resp.status_code >= 400:
            raise ODataError(
                f"{self.target.entity_set}: the OData service answered {resp.status_code} to "
                f"the {method}: {_message(resp)}"
            )

    async def _send(self, method: str, path: str, body: dict | None) -> Any:
        headers = dict(self.headers)
        if self.token is not None:
            headers[CSRF_HEADER] = self.token
        content = None
        if body is not None:
            kind = (
                "application/json" if self.target.v2 else "application/json;IEEE754Compatible=true"
            )
            headers["Content-Type"] = kind
            content = json.dumps(body).encode()
        return await self.client.request(method, self._url(path), headers=headers, content=content)


async def write(
    target: Target,
    operation: str,
    headers: dict,
    *,
    rows: list[dict] | None = None,
    keys: list[dict] | None = None,
    changes: dict | None = None,
) -> int:
    """Carry out ``operation`` on ``target``: ``rows`` inserted, or the rows ``keys`` name updated
    with ``changes`` or deleted (see the module's docstring). The rows written."""
    import httpx

    async with httpx.AsyncClient(timeout=60.0) as client:
        session = Session(target, headers, client)
        if operation == INSERT:
            assert rows is not None
            for row in rows:
                await session.send("POST", target.entity_set, payload(target, row))
            return len(rows)
        assert keys is not None
        if operation == UPDATE:
            assert changes is not None
            body = payload(target, changes)
            method = "MERGE" if target.v2 else "PATCH"
            for key in keys:
                await session.send(method, key_path(target, key), body)
            return len(keys)
        if operation == DELETE:
            for key in keys:
                await session.send("DELETE", key_path(target, key), None)
            return len(keys)
    raise ODataError(f"{target.entity_set}: {operation!r} is no write an OData table takes")
