# Copyright (c) 2026 Kenneth Stott
# Canary: 460798a4-b9d2-40a6-b160-3cb0d8452e3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ADBC interface backed by Provisa Arrow Flight (REQ-AK5)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.flight as fl

from provisa_client.client import flight_location
from provisa_client.encryption import ClientEncryptionService, build_client_encryption


def _auth_login(base_url: str, user: str, password: str) -> tuple[str | None, str | None]:
    """POST /auth/login and return (token, role), or (None, None) on failure."""
    try:
        r = httpx.post(
            f"{base_url}/auth/login",
            json={"username": user, "password": password},
        )
        if r.status_code == 200:
            body = r.json()
            # The key is ``access_token`` — both the basic and simple providers' /auth/login
            # answer with the OAuth2 field name. Reading ``token`` here always yielded None,
            # so every authenticated connection silently fell through to the unauthed path.
            return body.get("access_token"), body.get("role")
    except httpx.HTTPError:
        pass
    return None, None


def adbc_connect(
    url: str = "http://localhost:8001",
    *,
    user: str = "",
    password: str = "",
    role: str | None = None,
    org: str | None = None,
    port: int = 8815,
    flight_tls: bool | None = None,
    kms_provider: str | None = None,
    kms_key_arn: str | None = None,
    dek_cache_ttl: float = 300.0,
    _kms_client: Any = None,
) -> "AdbcConnection":
    """Create an ADBC-compatible connection backed by Arrow Flight.

    REQ-268/269/273: no connection ``mode``; ``role`` is an optional server-validated request,
    not a client-assumed identity.

    REQ-1235: ``org`` names the org the tickets are for. A multi-tenant deployment refuses a
    ticket that names none; a single-tenant deployment has no org to name, so leave it unset.

    REQ-711: ``port`` selects the Arrow Flight server port (default 8815) so callers can
    reach a Flight server bound to a non-default port.

    REQ-691: ``kms_provider`` + ``kms_key_arn`` enable client-side decryption of Arrow
    columns whose schema field metadata carries ``provisa_encrypted=true``.

    REQ-1228: ``flight_tls`` selects the Flight transport. Left unset it follows ``url``'s
    scheme — a deployment that serves its API over https serves Flight over TLS from the same
    certificate — so reaching a TLS listener needs no extra argument. Pass it explicitly to
    override, e.g. an https API in front of a plaintext Flight port on a private network.
    """
    base_url = url.rstrip("/")
    token, auth_role = _auth_login(base_url, user, password)
    if token:
        resolved_role: str | None = role or auth_role
    else:
        resolved_role = role or (
            user if user else None
        )  # design: username is role for unauthed access (REQ-AK5)

    flight_client = fl.connect(flight_location(base_url, port, flight_tls))  # pyright: ignore[reportPrivateImportUsage]

    return AdbcConnection(
        flight_client=flight_client,
        role=resolved_role,
        org=org,
        token=token,
        base_url=base_url,
        encryption=build_client_encryption(
            kms_provider=kms_provider,
            kms_key_arn=kms_key_arn,
            dek_cache_ttl=dek_cache_ttl,
            _client=_kms_client,
        ),
    )


class AdbcConnection:
    """ADBC connection interface backed by Arrow Flight."""

    def __init__(
        self,
        flight_client: fl.FlightClient,  # pyright: ignore[reportPrivateImportUsage]
        role: str | None,
        token: str | None,
        base_url: str,
        encryption: ClientEncryptionService | None = None,
        org: str | None = None,
    ) -> None:
        self._flight_client = flight_client
        self._role = role  # optional requested role; server-validated
        self._org = org  # REQ-1235: the org the tickets are for, or None when none was given
        self._token = token
        self._base_url = base_url
        self._encryption = encryption  # REQ-691: client-side column decrypt (or None)
        self._closed = False

    def cursor(self) -> "AdbcCursor":
        if self._closed:
            raise RuntimeError("Connection is closed")
        return AdbcCursor(connection=self)

    def close(self) -> None:
        self._closed = True
        try:
            self._flight_client.close()
        except Exception:
            pass

    def __enter__(self) -> "AdbcConnection":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


class AdbcCursor:
    """ADBC cursor that streams Arrow RecordBatches via Flight doGet."""

    def __init__(self, *, connection: AdbcConnection) -> None:
        self._conn = connection
        self._stream: fl.FlightStreamReader | None = None  # pyright: ignore[reportPrivateImportUsage]
        self._table: pa.Table | None = None
        self._rows: list[tuple] | None = None
        self._pos: int = 0
        self._closed = False

    def _build_ticket(self, query: str) -> fl.Ticket:  # pyright: ignore[reportPrivateImportUsage]
        # REQ-273: no mode; role sent only when requested and validated server-side against
        # the token's assignments.
        data: dict = {"query": query}
        if self._conn._role:
            data["role"] = self._conn._role
        if self._conn._org:  # REQ-1235
            data["org"] = self._conn._org
        if self._conn._token:
            data["token"] = self._conn._token
        return fl.Ticket(json.dumps(data).encode())  # pyright: ignore[reportPrivateImportUsage]

    def execute(self, query: str, parameters: Any = None) -> None:
        if self._closed:
            raise RuntimeError("Cursor is closed")
        if self._conn._closed:
            raise RuntimeError("Connection is closed")
        ticket = self._build_ticket(query)
        self._stream = self._conn._flight_client.do_get(ticket)
        self._table = None
        self._rows = None
        self._pos = 0

    def _ensure_table(self) -> pa.Table:
        if self._table is None:
            if self._stream is None:
                raise RuntimeError("No query has been executed")
            self._table = self._stream.read_all()
        return self._table

    def fetch_arrow_table(self) -> pa.Table:
        """Read all RecordBatches from stream and return as a pyarrow Table."""
        return self._ensure_table()

    def _encrypted_columns(self, tbl: pa.Table) -> list[str]:
        """Column names whose Arrow field metadata flags them encrypted (REQ-691)."""
        flagged: list[str] = []
        for field in tbl.schema:
            meta = field.metadata or {}
            if meta.get(b"provisa_encrypted") == b"true":
                flagged.append(field.name)
        return flagged

    def _ensure_rows(self) -> list[tuple]:
        if self._rows is None:
            tbl = self._ensure_table()
            pydict = tbl.to_pydict()
            enc_cols = self._encrypted_columns(tbl)
            if enc_cols:
                svc = self._conn._encryption
                if svc is None:
                    raise RuntimeError(
                        "server flagged encrypted columns but no kms_provider/kms_key_arn "
                        "was configured on this connection (REQ-691)"
                    )
                for col in enc_cols:
                    pydict[col] = [svc.decrypt_field(v) for v in pydict[col]]
            columns = list(pydict.keys())
            n = tbl.num_rows
            self._rows = [tuple(pydict[col][i] for col in columns) for i in range(n)]
        return self._rows

    def fetchone(self) -> tuple | None:
        rows = self._ensure_rows()
        if self._pos >= len(rows):
            return None
        row = rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self) -> list[tuple]:
        rows = self._ensure_rows()
        result = rows[self._pos :]
        self._pos = len(rows)
        return result

    @property
    def description(self) -> list[tuple] | None:
        if self._table is None and self._stream is None:
            return None
        tbl = self._ensure_table()
        schema = tbl.schema
        return [(field.name, None, None, None, None, None, None) for field in schema]

    def close(self) -> None:
        self._closed = True
        self._stream = None

    def __enter__(self) -> "AdbcCursor":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
