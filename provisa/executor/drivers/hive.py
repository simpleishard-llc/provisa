# Copyright (c) 2026 Kenneth Stott
# Canary: c40fa565-7a04-4f0d-a950-75efb23c289f
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Hive direct source driver (HiveServer2 over Thrift, via impyla).

Makes a Hive cluster's HiveServer2 endpoint a first-class NAMED SOURCE reachable on ANY engine —
distinct from ``hive``/``hive_s3`` as Trino-scanned lake storage (provisa/transpiler/router.py's
``_FILE_SOURCES``), which reads the warehouse files directly and never goes through HiveServer2 at
all. This driver is for the case where HiveServer2 itself is the only thing reachable (no direct
filesystem/S3 access to the warehouse, or a managed Hive deployment that only exposes HS2), and
Provisa needs to read it the same way any other RDB-shaped source is read-then-landed. The driver
imports lazily so this module loads even where impyla is not installed.
"""

from __future__ import annotations

from typing import Any

from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.executor.drivers.pooled import SingleStatementConnectionDriver, run_dbapi
from provisa.executor.drivers.row_load import BatchLimits
from provisa.executor.result import QueryResult
from provisa.transpiler.bind_style import PYFORMAT, BoundStatement


class HiveDriver(SingleStatementConnectionDriver):
    """impyla is DB-API ``threadsafety = 1``: a connection per statement, from the pool (see
    ``pooled``)."""

    #: REQ-913: impyla's ``paramstyle`` is pyformat, ``%(pN)s`` by name.
    bind_style = PYFORMAT
    #: REQ-586: each INSERT is a job on the cluster, so it holds as many rows as its text may.
    load_limits = BatchLimits(rows=5000, values=50_000)

    def __init__(self) -> None:
        self._extra: dict[str, str] = {}

    def configure(self, extra: dict[str, str]) -> None:
        """``auth_mechanism`` (default ``PLAIN``, overridable to e.g. ``GSSAPI`` for Kerberos) from
        ``Source.federation_hints``. Stock HiveServer2's default auth (``hive.server2.authentication
        =NONE``) speaks SASL PLAIN and accepts any username/password, including empty — verified
        live against apache/hive:4.0.0's HiveServer2 service; ``NOSASL`` (impyla's Impala-oriented
        default) skips the SASL handshake entirely and a stock HS2 drops the connection immediately
        (``TSocket read 0 bytes``) rather than falling back, so PLAIN must be the default here even
        with no password, not just when one is set."""
        self._extra = dict(extra)

    # Async only for the DirectDriver awaitable contract; connects synchronously in-thread.
    async def connect(
        self,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:
        from impala.dbapi import connect as hs2_connect  # pyright: ignore[reportMissingImports]

        auth_mechanism = self._extra.get("auth_mechanism") or "PLAIN"

        def _open() -> Any:
            return hs2_connect(
                host=host,
                port=port or 10000,
                database=database or None,
                user=user or None,
                password=password or None,
                auth_mechanism=auth_mechanism,
            )

        self._open_pool(
            _open, min_pool=min_pool, max_pool=max_pool, name=f"hive:{host}:{port}/{database}"
        )

    def _run(self, conn: Any, statement: BoundStatement) -> QueryResult:
        return run_dbapi(conn, statement, self.bind_style, lambda cur: cur.cancel_operation)

    def _stream_cancel(self, conn: Any, cursor: Any) -> None:
        cursor.cancel_operation()  # impyla's cancel of the running HiveServer2 operation

    def _is_broken(self, exc: BaseException) -> bool:
        # The Thrift transport or the HTTP transport failed, or the session is gone. A statement
        # HiveServer2 rejected is HiveServer2Error, which leaves the connection usable.
        from impala.error import (  # pyright: ignore[reportMissingImports]
            DisconnectedError,
            HttpError,
            InterfaceError,
        )
        from thrift.transport.TTransport import (  # pyright: ignore[reportMissingImports]
            TTransportException,
        )

        return isinstance(
            exc,
            (TTransportException, HttpError, DisconnectedError, InterfaceError, ConnectionError),
        )
